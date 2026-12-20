"""Regression cases from patrols 308–310. No ROS commands or hardware."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from jubjub_robot.bin_sorter import BinSorter
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult
from test_v2_collection_pipeline import FakeAdapter, FakeInputs, FakeNavigator, FakePickExecutor, make_track


class FieldPatrol(unittest.IsolatedAsyncioTestCase):

    async def test_pre_stop_frames_delivered_after_arrival_are_ignored(self):
        from types import SimpleNamespace as NS
        from jubjub_robot.robot_inputs import RobotInputs
        self.inputs.get_clock = lambda: NS(now=lambda: NS(nanoseconds=300))
        self.inputs.candidate_frames = [[{"old": True}]]
        self.inputs.begin_observation = lambda: RobotInputs.begin_observation(self.inputs)
        self.inputs.manager = self.m
        self.inputs.stamp_data = RobotInputs.stamp_data
        self.inputs.is_fresh = lambda _: True
        self.m.update_tracks([self.target])
        self.m._begin_observation()
        self.assertEqual(self.inputs.candidate_frames, [])
        self.assertEqual(self.m.latest_tracks, [])
        rev = self.m.candidate_revision
        for t in (200, 280, 350):
            msg = NS(header=NS(stamp=NS(sec=0, nanosec=t), frame_id="camera"), detections=[])
            RobotInputs.on_detections(self.inputs, msg)
            self.assertEqual(self.m.candidate_revision, rev + int(t >= 300))
        self.assertEqual(len(self.inputs.candidate_frames), 1)

    async def test_paused_restore_waits_for_explicit_resume(self):
        from jubjub_robot.jubjub_manager import RobotState
        self.m.state = RobotState.PATROLLING
        await self.m.accept_stop({"patrol_id": 309})
        restore = asyncio.create_task(self.m._prepare_view(False))
        await asyncio.sleep(.025)
        self.assertFalse(self.picker.views)
        self.assertFalse(restore.done())
        self.assertEqual(await self.m.accept_resume({"patrol_id": 309}), (True, None))
        await asyncio.wait_for(restore, .4)
        self.assertEqual(self.picker.views, [False])


    async def test_ack_disconnect_during_resume_or_return_does_not_wake_waiters(self):
        from jubjub_robot.jubjub_manager import RobotState
        self.m.state = RobotState.PATROLLING
        data = {"patrol_id": 309}
        await self.m.accept_stop(data)
        async def disconnect(*args):
            await asyncio.sleep(0)
            self.assertTrue(self.m.user_pause_event.is_set())
            self.assertFalse(self.m.user_resume_event.is_set())
            self.assertFalse(self.m.stop_requested)
            raise ConnectionError("no connection")
        self.adapter.send_command_ack = disconnect
        for command in ("patrol_resume", "patrol_return"):
            with self.assertRaises(ConnectionError):
                await self.m.handle_command({"type": command, "message_id": command, "data": data})
            self.assertEqual(self.m.state, RobotState.PAUSED)
        self.assertEqual(await self.m.accept_stop(data), (True, None))
        self.assertEqual(await self.m.accept_stop({"patrol_id": 999}), (False, "not_working"))

    async def _field_route(self, material, marker, *, missing=False, unchanged=False, lost=False):
        """Real manager, visual checks and sorter with synthetic frames and fake hardware."""
        import numpy as np
        del self.m._move_until_target
        self.m.waypoint_collection = True
        self.m.waypoint_observe_s = .18
        self.m.confirm_timeout_s = .7
        self.nav.plan = list
        self.nav.cancel = AsyncMock()
        self.adapter.send_command_ack = AsyncMock()
        self.inputs.wait_stopped = AsyncMock(return_value=True)
        self.sorter._move_steps = AsyncMock(return_value=True)
        self.sorter._calibrate_fk_offset = AsyncMock()
        self.sorter.scan_markers = AsyncMock(return_value={} if missing else {marker: (.2, .1, .1)})
        self.sorter._read_gripper_pulse = AsyncMock(return_value=510)
        self.sorter._plan_drop = AsyncMock(return_value=(500,) * 5)
        self.sorter._drop_to_side = AsyncMock(return_value=(True, None))
        empty = np.full((180, 320, 3), (200, 120, 40), dtype=np.uint8)
        loaded = empty.copy()
        loaded[55:125, 120:205] = (20, 20, 230)
        self.sorter._fresh_hover_frame = AsyncMock(side_effect=[loaded, loaded, loaded if unchanged else empty])
        if lost:
            self.picker.deposit = AsyncMock(return_value=(False, "deposit_grip_lost"))
        route = []
        async def drive(x, y):
            route.append((x, y))
            for stamp in (1, 2):
                self.m.update_tracks([make_track(98, stamp=stamp)])
            await asyncio.sleep(.02)
            self.inputs.position = self.inputs.odom_position = dict(x=x, y=y, yaw=0.)
            return NavigationResult.SUCCEEDED
        self.nav.go_patrol = drive

        async def frames():
            stamp = 11
            while True:
                if self.m.phase in ("observing", "confirming"):
                    self.m.update_tracks([make_track(25, stamp=stamp, x=.26, material=material)])
                elif self.m.phase == "picking":
                    self.m.update_candidates([])
                stamp += 1
                await asyncio.sleep(.025)
        feed = asyncio.create_task(frames())
        try:
            await self.m.handle_command({"type": "patrol_start", "message_id": "route",
                                         "data": {"patrol_id": 312, "home": dict(x=-2., y=0.),
                                                  "points": [dict(seq=1, x=0., y=0.)]}})
            await asyncio.wait_for(self.m.patrol_task, 4.)
        finally:
            feed.cancel()
            await asyncio.gather(feed, return_exceptions=True)
        self.adapter.send_command_ack.assert_awaited_once_with("route", True, None)
        self.assertEqual(route, [(0., 0.), (-2., 0.)])
        self.nav.cancel.assert_not_awaited()
        self.assertEqual([t["track_id"] for t in self.picker.picked], [25], self.adapter.events)
        events = self.adapter.events
        self.assertEqual([k for k, _ in events[:-1]], ["detection", "pick_result", "point_arrived"])
        self.assertEqual(events[0][1]["detection_id"], events[1][1]["detection_id"])
        self.assertEqual(events[1][1]["result"], "failed" if lost else "collected")
        if lost:
            self.sorter.scan_markers.assert_not_awaited()
        else:
            self.assertEqual(self.picker.deposited, [material])
            self.assertEqual(self.sorter.scan_markers.await_count, 2 if missing else 1)
            for call in self.sorter.scan_markers.await_args_list:
                self.assertEqual(call.kwargs["target_ids"], {marker})
        if missing or lost:
            self.sorter._drop_to_side.assert_not_awaited()
        else:
            self.sorter._drop_to_side.assert_awaited_once_with("left" if marker == 0 else "right", (500,) * 5)
        self.assertEqual(self.sorter.has_items(), missing)
        if missing:
            self.assertEqual(events[-1], ("patrol_end", {"patrol_id":312, "result":"stopped"}))
            self.assertEqual(self.m.phase, "sort_partial")
            self.assertIn("마커 미확인", self.m.phase_detail)
        elif lost:
            self.assertEqual(events[-1][0], "error")
            self.assertEqual(events[-1][1]["action"], "stopped")
            expected = "deposit_grip_lost"
            self.assertIn(expected, events[-1][1]["detail"])
        else:
            self.assertEqual(events[-1], ("patrol_end", {"patrol_id": 312, "result": "completed"}))

    async def test_full_route_left_bin(self):
        await self._field_route("plastic", 0)

    async def test_full_route_right_bin(self):
        await self._field_route("general", 3)

    async def test_full_route_missing_marker(self):
        await self._field_route("plastic", 0, missing=True)

    async def test_full_route_unchanged_basket(self):
        await self._field_route("general", 3, unchanged=True)

    async def test_full_route_unverified_deposit(self):
        await self._field_route("plastic", 0, lost=True)


    async def test_pause_during_result_keeps_resume_available(self):
        from jubjub_robot.jubjub_manager import RobotState
        self.m.state = RobotState.PATROLLING
        self.m._pick_visual_status = AsyncMock(return_value="held")
        async def send(kind, data):
            if kind == "pick_result":
                self.assertEqual(await self.m.accept_stop({"patrol_id": 309}), (True, None))
        self.adapter.send_event = send
        await self.m.handle_detection(self.target)
        self.assertEqual(self.m.state, RobotState.PAUSED)
        self.assertEqual(await self.m.accept_resume({"patrol_id": 309}), (True, None))
        self.assertEqual(self.m.state, RobotState.PATROLLING)

    async def test_pause_during_surface_lookup_prevents_pick(self):
        from jubjub_robot.jubjub_manager import RobotState
        self.m.state = RobotState.PATROLLING
        async def interrupt(track):
            self.assertEqual(await self.m.accept_stop({"patrol_id": 309}), (True, None))
            return None
        self.inputs.grasp_point = interrupt
        self.m._pick_visual_status = AsyncMock(return_value="held")
        await self.m.handle_detection(self.target)
        self.assertFalse(self.picker.picked)
        self.assertFalse(self.picker.deposited)
        self.assertEqual(self.adapter.events[-1][1]["result"], "failed")
        self.assertEqual(self.m.state, RobotState.PAUSED)

    async def test_pause_ack_loss_never_resumes_navigation(self):
        from jubjub_robot.jubjub_manager import RobotState
        self.m.state = RobotState.PATROLLING
        self.adapter.send_command_ack = AsyncMock(side_effect=ConnectionError("disconnected"))
        with self.assertRaises(ConnectionError):
            await self.m.handle_command({"type": "patrol_stop", "message_id": "a",
                                         "data": {"patrol_id": 309}})
        self.assertEqual(self.m.state, RobotState.PAUSED)
        self.assertTrue(self.m.user_pause_event.is_set())
        self.assertFalse(self.m.user_resume_event.is_set())

    async def test_no_retry_when_jaw_did_not_reopen(self):
        self.picker.move_gripper = AsyncMock(return_value=510)
        self.m._pick_visual_status = AsyncMock(return_value="present")
        self.m._side_retry_target = AsyncMock(return_value=self.target)
        with self.assertRaisesRegex(RuntimeError, "gripper_release_unconfirmed"):
            await self.m.handle_detection(self.target)
        self.m._side_retry_target.assert_not_awaited()
        self.assertEqual(len(self.picker.picked), 1)
        self.assertTrue(self.m.stop_requested)
        self.assertEqual(self.adapter.events[-1][1]["reason"], "gripper_release_unconfirmed")

    async def test_no_retry_when_release_feedback_lost(self):
        self.picker.move_gripper = AsyncMock(side_effect=RuntimeError("no feedback"))
        self.m._pick_visual_status = AsyncMock(return_value="present")
        self.m._side_retry_target = AsyncMock(return_value=self.target)
        with self.assertRaisesRegex(RuntimeError, "gripper_release_unconfirmed"):
            await self.m.handle_detection(self.target)
        self.m._side_retry_target.assert_not_awaited()
        self.assertTrue(self.m.stop_requested)

    def setUp(self):
        self.sorter = BinSorter(node=None)
        self.adapter = FakeAdapter()
        self.inputs = FakeInputs()
        self.nav = FakeNavigator()
        self.picker = FakePickExecutor()
        self.m = JubjubManager(self.adapter, self.nav, self.picker, self.inputs, bin_sorter=self.sorter)
        self.m.patrol_id = 309
        self.m.home = {"x": -2., "y": 0.}
        self.m.image_size = (640, 360)
        self.m._move_until_target = AsyncMock(return_value=(NavigationResult.SUCCEEDED, None))
        self.target = {**make_track(25, stamp=10, x=.26, y=0., odom_x=.26, odom_y=0.),
                       "bbox": [183, 179, 326, 304]}

    async def test_unknown_bin_does_not_grab_empty_or_silently_complete(self):
        self.picker.deposit = AsyncMock(return_value=(False, "deposit_grip_lost"))
        self.m._pick_visual_status = AsyncMock(return_value="held")
        await self.m.handle_detection(self.target)
        self.sorter.empty_at_home = AsyncMock()
        await self.m.return_home("completed")
        self.sorter.empty_at_home.assert_not_awaited()
        self.assertFalse(self.sorter.has_items())
        name, event = self.adapter.events[-1]
        self.assertEqual(name, "error")
        self.assertIn("deposit_grip_lost", event["detail"])
        self.assertEqual(event["action"], "stopped")

    async def test_user_pause_cancels_home_alignment_without_sorting(self):
        self.sorter.record("plastic")
        self.sorter.empty_at_home = AsyncMock()
        done = asyncio.Event()
        async def align(*a, **kw):
            self.m.pause_action = "pause"
            await done.wait()
            return NavigationResult.CANCELED
        self.nav.go_to = align
        self.nav.cancel = AsyncMock(side_effect=done.set)
        await asyncio.wait_for(self.m.return_home("completed"), 1.)
        self.nav.cancel.assert_awaited_once()
        self.sorter.empty_at_home.assert_not_awaited()
        self.assertEqual(self.adapter.events[-1][0], "error")

    async def test_home_failure_never_claims_completion(self):
        self.sorter.record("plastic")
        self.sorter._move_steps = AsyncMock(return_value=True)
        self.sorter._calibrate_fk_offset = AsyncMock()
        self.sorter.scan_markers = AsyncMock(return_value={})
        await self.m.return_home("completed")
        self.assertEqual(self.sorter.scan_markers.await_count, 2)
        self.assertTrue(self.sorter.has_items())
        self.assertEqual(self.adapter.events[-1], ("patrol_end", {"patrol_id":309, "result":"stopped"}))
        self.assertEqual(self.m.phase, "sort_partial")
        self.assertIn("배출 미완료", self.m.phase_detail)
        self.assertIn("왼쪽 1개 마커 미확인", self.m.phase_detail)

    async def test_extra_scan_only_requests_missing_marker(self):
        self.sorter._move_steps = AsyncMock(return_value=True)
        self.sorter._calibrate_fk_offset = AsyncMock()
        self.sorter.scan_markers = AsyncMock(side_effect=[{3: (.2, -.1, .1)}, {0: (.2, .1, .1)}])
        self.assertEqual(set(await self.sorter.scan_for_sides(["left", "right"])), {0, 3})
        self.assertEqual(self.sorter.scan_markers.await_args.kwargs["target_ids"], {0})

    async def test_waypoint_mode_waits_for_stop_and_skips_mid_leg_targets(self):
        self.m.waypoint_collection = True
        self.inputs.wait_stopped = AsyncMock(return_value=True)
        self.m._select_target = Mock(return_value=None)
        self.m._select_image_candidate = Mock(return_value=None)
        self.m._approach_and_pick = AsyncMock()
        self.nav.cancel = AsyncMock()
        async def leg(x, y):
            self.m.perception_updated.set()
            await asyncio.sleep(.03)
            self.m._select_target.assert_not_called()
            return NavigationResult.SUCCEEDED
        self.nav.go_patrol = leg
        del self.m._move_until_target
        self.m.waypoint_observe_s = .04
        result = await self.m._visit_point({"seq": 1, "x": .8, "y": 0.})
        self.assertEqual(result, NavigationResult.SUCCEEDED)
        self.nav.cancel.assert_not_awaited()
        self.inputs.wait_stopped.assert_awaited_once()
        self.m._select_target.assert_called()
        self.m._approach_and_pick.assert_not_awaited()

    async def test_waypoint_one_target_only_after_new_observations(self):
        self.m.waypoint_collection = True
        self.m.waypoint_observe_s = .15
        self.m._approach_and_pick = AsyncMock()
        self.m._collect_pending_targets = AsyncMock()
        self.m._move_until_target.side_effect = [(NavigationResult.SUCCEEDED, None)]
        async def feed():
            await asyncio.sleep(.04)
            self.m.update_tracks([self.target])
            self.m.update_tracks([{**self.target, "last_seen": {"sec": 11, "nanosec": 0}}])
        pending = asyncio.create_task(feed())
        result = await self.m._visit_point({"seq": 1, "x": 0., "y": 0.})
        await pending
        self.assertEqual(result, NavigationResult.SUCCEEDED)
        self.m._approach_and_pick.assert_awaited_once()
        self.m._collect_pending_targets.assert_not_awaited()
        self.m._move_until_target.assert_awaited_once()

    async def test_waypoint_stop_blocks_arm(self):
        self.m.waypoint_collection = True
        self.inputs.wait_stopped = AsyncMock(return_value=False)
        self.m._approach_and_pick = AsyncMock()
        self.m._collect_pending_targets = AsyncMock()
        self.m._select_target = Mock(side_effect=[self.target, None])
        with self.assertRaisesRegex(RuntimeError, "navigation_stop_unconfirmed"):
            await self.m._visit_point({"seq": 1, "x": .8, "y": 0.})
        self.m._approach_and_pick.assert_not_awaited()

    async def test_329_plastic_height_spike_waits_for_real_new_frames(self):
        self.m.camera_focal_px = (358.47567749,)*2
        def plastic(stamp, x, y, z, box, depth):
            return dict(make_track(10, stamp, x=x, y=y, z=z), bbox=box, depth_m=depth)
        # Actual odom, size and depth from 10:43:11.623 through 10:43:13.002.
        target = plastic(11, 2.5393, .3272, .1153, [241,32,294,73], .866)
        spike = plastic(12, 2.5075, .3245, .1154, [224,39,279,90], .802)
        self.assertTrue(self.m._is_excluded_target(spike))
        self.inputs.position = dict(x=1.68, y=.2, yaw=0.)
        self.inputs.odom_position = self.inputs.position.copy()
        self.m.update_tracks([spike])
        self.m._prepare_view = AsyncMock()
        self.m._approach_target = AsyncMock(return_value=False)
        t = asyncio.create_task(self.m._approach_and_pick(target, dict(seq=0, x=4., y=.3)))
        try:
            for frame in [plastic(13, 2.5243, .3308, .1116, [221,41,280,87], .815),
                          plastic(14, 2.543, .3361, .1119, [199,47,256,94], .783)]:
                await asyncio.sleep(.025)
                self.m._approach_target.assert_not_awaited()
                self.m.update_tracks([frame])
            await asyncio.wait_for(t, 1.)
            self.m._approach_target.assert_awaited_once()
            self.assertEqual(self.m._approach_target.await_args.args[0]["last_seen"]["sec"], 14)
        finally:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)

    async def test_329_grasp_reapproach_then_remeasure(self):
        center = make_track(11, 20, x=.297, material="general")
        def surface(x):
            return (dict(x=x, y=0., z=.051, odom_x=x, odom_y=0., odom_z=.051), .2, .062)
        self.inputs.grasp_point = AsyncMock(side_effect=[surface(.31028), surface(.304)])
        async def move(point, **kw):
            self.assertAlmostEqual(point["x"], .077)
            self.assertFalse(kw["allow_collection"])
            self.inputs.odom_position["x"] = self.inputs.position["x"] = point["x"]
            return NavigationResult.SUCCEEDED, None
        self.m._move_until_target = AsyncMock(side_effect=move)
        self.m._observe_target = AsyncMock(return_value=make_track(11, 22, x=.295, material="general"))
        self.m._pick_visual_status = AsyncMock(return_value="held")
        await self.m.handle_detection(center)
        self.m._move_until_target.assert_awaited_once()
        self.assertEqual(self.m._observe_target.await_args.kwargs["required_count"], 2)
        self.assertEqual(self.inputs.grasp_point.await_count, 2)
        self.assertEqual(len(self.picker.picked), 1)
        self.assertAlmostEqual(self.picker.picked[0]["odom_x"], .304)
        self.assertAlmostEqual(self.m._distance_to(self.picker.picked[0]), .227)

    async def test_329_ik_failure_retries_once_only(self):
        self.inputs.grasp_point = AsyncMock(return_value=(dict(x=.26,y=0.,z=.04), .1, .04))
        self.m._correct_pick_distance = AsyncMock(return_value=self.target)
        self.picker.pick_result = (False, "target_unreachable")
        await self.m.handle_detection(self.target)
        self.m._correct_pick_distance.assert_awaited_once()
        self.assertEqual(len(self.picker.picked), 2)
        self.assertFalse(self.picker.deposited)

    async def test_329_blocked_correction_no_arm_extension(self):
        self.nav.approach_allowed = Mock(return_value=False)
        self.inputs.grasp_point = AsyncMock(return_value=(dict(x=.31028,y=0.,z=.04), .1, .04))
        await self.m.handle_detection(self.target)
        self.m._move_until_target.assert_not_awaited()
        self.assertFalse(self.picker.picked)
        self.assertFalse(self.picker.deposited)

    async def test_329_drop_gate_at_both_checks(self):
        for pulse in (651, 654, 660, 661, 665):
            sorter = BinSorter(node=None, dry_run=True)
            sorter.record("plastic")
            sorter._move_steps = AsyncMock(return_value=True)
            sorter._read_gripper_pulse = AsyncMock(return_value=pulse)
            sorter._drop_to_side = AsyncMock(return_value=(True, None))
            ok, _ = await sorter.empty_at_home()
            self.assertEqual(ok, pulse <= 660)
            self.assertEqual(sorter._drop_to_side.await_count, int(pulse <= 660))
            sorter.dry_run = False
            from test_bin_clearance import install_drop_test_path
            goal = install_drop_test_path(sorter, "left")
            ok, _ = await BinSorter._drop_to_side(sorter, "left", goal)
            self.assertEqual(ok, pulse <= 660)

    async def _lift331(self, pulse, *, frames=2, depth=None, duplicate=False, second=False):
        from unittest.mock import patch
        self.picker.pick_contact = pulse
        target = dict(self.target, class_id=1, material="plastic", bbox=[231, 207, 369, 287])
        self.inputs.refine_candidate = AsyncMock(return_value=None if depth is None else {"depth_m": depth})
        clock = Mock()
        clock.monotonic.return_value = 0.
        stream = iter(range(1, frames + 1))

        async def publish(_):
            i = next(stream, None)
            if i is None:
                clock.monotonic.return_value = 10.
                return
            clock.monotonic.return_value += .25
            row = dict(stamp=dict(sec=1 if duplicate else i, nanosec=0), class_id=0,
                       class_name="general", confidence=.8, bbox=[228, 85, 544, 354],
                       depth_m=0., depth_sample_ratio=.02, has_depth=False)
            self.m.update_candidates([row, row.copy()] if second else [row])

        with patch("jubjub_robot.jubjub_manager.time", clock), \
                patch("jubjub_robot.jubjub_manager.asyncio.sleep", new=publish):
            return await self.m._pick_visual_status(target)

    async def test_331_close_object_relabel(self):
        self.assertEqual(await self._lift331(603), "held")
        self.assertEqual(await self._lift331(660, depth=.19), "held")
        for kw in (dict(frames=1), dict(duplicate=True), dict(second=True), dict(depth=.32)):
            self.assertEqual(await self._lift331(603, **kw), "unknown")
        for pulse in (None, 155, 665, 666):
            self.assertEqual(await self._lift331(pulse), "unknown")

    def _prepare331(self, states):
        self.inputs.grasp_point = AsyncMock(return_value=(dict(x=.26, y=0., z=.04), .2, .05))
        self.m._pick_visual_status = AsyncMock(side_effect=states)
        self.m._observe_target = AsyncMock(return_value=dict(self.target, track_id=26,
                                                             last_seen=dict(sec=11, nanosec=0)))
        self.m._side_retry_target = AsyncMock(return_value=dict(self.target, track_id=27))

    async def test_331_retry_sequence(self):
        self._prepare331(["present", "present", "held"])
        await self.m.handle_detection(self.target)
        self.assertEqual([t["track_id"] for t in self.picker.picked], [25, 26, 27])
        self.assertEqual(self.inputs.grasp_point.await_count, 3)
        self.assertEqual(len(self.picker.gripper_moves), 2)
        self.assertEqual(len(self.picker.deposited), 1)
        self.assertEqual(len(self.adapter.events), 2)

    async def test_331_stationary_success_no_side_step(self):
        self._prepare331(["present", "held"])
        await self.m.handle_detection(self.target)
        self.assertEqual(len(self.picker.picked), 2)
        self.m._side_retry_target.assert_not_awaited()
        self.assertEqual(len(self.picker.deposited), 1)

    async def test_331_no_fourth_attempt(self):
        self._prepare331(["present"] * 3)
        await self.m.handle_detection(self.target)
        self.assertEqual(len(self.picker.picked), 3)
        self.assertFalse(self.picker.deposited)
        self.m._side_retry_target.assert_awaited_once()

    async def test_331_ambiguous_lift_stops_retry(self):
        self._prepare331(["unknown"])
        await self.m.handle_detection(self.target)
        self.m._observe_target.assert_not_awaited()
        self.m._side_retry_target.assert_not_awaited()
        self.assertFalse(self.picker.deposited)

    async def test_331_no_retry_after_interrupt(self):
        self._prepare331(["present"])
        async def stop():
            self.m.request_stop()
            return True
        self.m._open_gripper_safe = stop
        await self.m.handle_detection(self.target)
        self.m._observe_target.assert_not_awaited()
        self.m._side_retry_target.assert_not_awaited()

    def _drop_setup331(self):
        from types import SimpleNamespace as NS
        self.inputs.global_costmap = NS(header=NS(stamp=1))
        self.inputs.is_fresh = lambda _: True
        self.nav.approach_allowed = Mock(return_value=True)
        self.inputs.position["yaw"] = 3.141592653589793
        def arrive(x, y, yaw):
            self.inputs.position = dict(x=x, y=y, yaw=yaw)
            self.inputs.odom_position = dict(x=-x, y=-y, yaw=0.)
        self.nav.on_go_to = arrive

    async def test_670_stopped_offset_rescans_but_wrong_direction_stops(self):
        self._drop_setup331()
        def arrive(x, y, yaw):
            self.inputs.odom_position = dict(x=.105, y=.106, yaw=.079)
        self.nav.on_go_to = arrive
        self.assertTrue(await self.m._approach_drop(.01253, .08002))
        self.inputs.odom_position = dict(x=0., y=0., yaw=0.)
        self.assertFalse(await self.m._approach_drop(.01253, -.08002))

    async def test_670_travel_box_reach_rescans_before_any_pick(self):
        from jubjub_robot.collection_geometry import TRAVEL_PULSES, SCAN_PULSES
        self.sorter.record("plastic")
        self.sorter._move_steps = AsyncMock(return_value=True)
        self.sorter._calibrate_fk_offset = AsyncMock(return_value=True)
        self.sorter._plan_drop = AsyncMock()
        poses = []
        async def observe(**kw):
            poses.append(self.sorter._move_steps.await_args.args[0][0])
            if len(poses) == 1:
                self.sorter.last_marker_checks[0] = (6, (.27953, .06718, .22), "reach")
            return {}
        self.sorter.scan_markers = AsyncMock(side_effect=observe)
        move = AsyncMock(return_value=True)
        ok, reason = await self.sorter.empty_with_approach(move)
        self.assertFalse(ok)
        self.assertEqual(poses, [TRAVEL_PULSES, TRAVEL_PULSES, SCAN_PULSES])
        move.assert_awaited_once()
        self.sorter._plan_drop.assert_not_awaited()
        self.assertTrue(self.sorter.has_items())

    async def test_331_marker_reach_travel_scan_respects_base_yaw(self):
        from jubjub_robot.bin_sorter import drop_approach_offset
        self._drop_setup331()
        raw = (.282823, -.332614, .14049)
        dx, dy = drop_approach_offset({3: raw})
        self.assertTrue(0 <= dx <= .20 and -.20 <= dy < 0)
        self.assertLessEqual((dx**2 + dy**2)**.5, .20)
        self.assertTrue(await self.m._approach_drop(dx, dy))
        self.assertAlmostEqual(self.nav.goals[0][0], -dx)
        self.assertAlmostEqual(self.nav.goals[0][1], -dy)
        self.assertAlmostEqual(self.nav.goals[0][2], self.inputs.position["yaw"])

    async def test_331_drop_rejects_blocked_stale_stop_no_motion(self):
        self._drop_setup331()
        self.inputs.is_fresh = lambda _: False
        self.assertFalse(await self.m._approach_drop(.04, -.19))
        self.inputs.is_fresh = lambda _: True
        self.nav.approach_allowed.side_effect = [True, True, False]
        self.assertFalse(await self.m._approach_drop(.04, -.19))
        self.nav.approach_allowed.side_effect = None
        self.assertFalse(self.nav.goals)
        self.nav.on_go_to = None
        self.assertFalse(await self.m._approach_drop(.04, -.19))
        self.m.request_stop()
        self.assertFalse(await self.m._approach_drop(.04, -.19))
        self.assertEqual(len(self.nav.goals), 1)

    async def test_331_rescan_does_not_erase_first_view_and_no_blind_drop(self):
        self.sorter.record("general")
        self.sorter._move_steps = AsyncMock(return_value=True)
        self.sorter._calibrate_fk_offset = AsyncMock(return_value=True)
        self.sorter._plan_drop = AsyncMock()
        checks = iter([(13, (.282823, -.332614, .14049), "reach"), (1, None, "samples"),
                       (0, None, "samples"), (0, None, "samples")])
        async def scan(**kw):
            self.sorter.last_marker_checks = {3: next(checks)}
            return {}
        self.sorter.scan_markers = AsyncMock(side_effect=scan)
        move = AsyncMock(return_value=True)
        ok, reason = await self.sorter.empty_with_approach(move)
        self.assertFalse(ok)
        self.assertEqual(reason, "right:marker_unconfirmed")
        move.assert_awaited_once()
        self.assertEqual(self.sorter.scan_markers.await_count, 4)
        self.sorter._plan_drop.assert_not_awaited()
        self.assertTrue(self.sorter.has_items())

    def test_331_no_approach_when_unnecessary_or_unsafe(self):
        from jubjub_robot.bin_sorter import drop_approach_offset
        for points in ({}, {3: (.26, -.11, .13)}, {3: (1.201, -.11, .13)},
                       {3: (.42, -.1, .32)}, {3: (.42, .1, .13), 0: (.42, -.1, .13)}):
            self.assertIsNone(drop_approach_offset(points))
        self.assertIsNotNone(drop_approach_offset({3: (.90, -.11, .13)}))
        self.assertIsNotNone(drop_approach_offset({0: (.38, .14, .13), 3: (.38, -.14, .13)}))

    async def test_331_raw_costmap_fallback(self):
        from types import SimpleNamespace as NS
        from jubjub_robot.robot_inputs import RobotInputs
        self._drop_setup331()
        self.inputs.global_costmap = None
        origin = NS(position=NS(x=-.5, y=-.5), orientation=NS(x=0., y=0., z=0., w=1.))
        grid = NS(metadata=NS(size_x=10, size_y=10, resolution=.1, origin=origin),
                  header=NS(stamp=1, frame_id="map"), data=[0]*100)
        self.inputs.drop_raw_costmap = grid
        self.inputs.raw_drop_path_clear = lambda path: RobotInputs.raw_drop_path_clear(self.inputs, path)
        for cost in (253, 254, 255):
            grid.data[64] = cost
            self.assertFalse(await self.m._approach_drop(.04, -.19))
        self.assertFalse(self.nav.goals)
        grid.data[64] = 0
        self.assertTrue(await self.m._approach_drop(.04, -.19))

    async def test_331_full_home_flow_requires_new_ik_after_translation(self):
        self._drop_setup331()
        self.sorter.record("general")
        self.m.home_sort_yaw = None
        self.sorter._move_steps = AsyncMock(return_value=True)
        self.sorter._calibrate_fk_offset = AsyncMock(return_value=True)
        count = 0
        async def scan(**kw):
            nonlocal count
            count += 1
            if count == 1:
                self.sorter.last_marker_checks = {3: (13, (.282823, -.332614, .14049), "reach")}
                return {}
            if count == 2:
                self.sorter.last_marker_checks = {3: (1, None, "samples")}
                return {}
            self.assertEqual(len(self.nav.goals), 1)
            self.assertFalse(self.sorter.drop_points_base)
            return {3: (.246, -.138, .14)}
        self.sorter.scan_markers = AsyncMock(side_effect=scan)
        async def check_ik(side):
            self.assertEqual(side, "right")
            self.assertEqual(self.sorter.drop_points_base, {3: (.246, -.138, .14)})
            return None
        self.sorter._plan_drop = AsyncMock(side_effect=check_ik)
        await self.m.return_home("completed")
        self.assertEqual(count, 3)
        self.sorter._plan_drop.assert_awaited_once_with("right")
        self.assertTrue(self.sorter.has_items())
        self.assertIn("drop_pose_unconfirmed", self.adapter.events[-1][1]["detail"])

    async def test_331_no_reposition_after_motion_failure_or_scatter(self):
        self.sorter.record("general")
        move = AsyncMock()
        for reason in ("scatter", "geometry", "samples"):
            async def failed():
                self.sorter.last_marker_checks = {3: (8, (.28, -.33, .14), reason)}
                return False, "right:marker_unconfirmed"
            self.sorter.empty_at_home = failed
            ok, _ = await self.sorter.empty_with_approach(move)
            self.assertFalse(ok)
        move.assert_not_awaited()

    async def test_331_same_floor_location_with_different_tracker_ids(self):
        async def feed():
            for i, label, x in [(10, "plastic", .248), (11, "can", .249)]:
                await asyncio.sleep(.03)
                self.m.update_tracks([dict(self.target, track_id=i, material=label, x=x, odom_x=x,
                                           last_seen=dict(sec=i+1, nanosec=0))])
        target = dict(self.target, material="general")
        feeder = asyncio.create_task(feed())
        fresh = await self.m._stationary_retry_target(target)
        await feeder
        self.assertIsNotNone(fresh)
        self.assertEqual((fresh["track_id"], fresh["material"]), (11, "general"))

    async def test_331_missing_left_does_not_veto_known_right(self):
        from unittest.mock import patch
        import numpy as np
        self.sorter.record("general")
        self.sorter.record("plastic")
        self.sorter._move_steps = AsyncMock(return_value=True)
        async def scan(sides):
            if self.sorter.scan_for_sides.await_count == 1:
                self.sorter.last_marker_checks = {0: (0, None, "samples"),
                                                  3: (13, (.282823, -.332614, .14049), "reach")}
                return {}
            return {3: (.246, -.138, .14)}
        self.sorter.scan_for_sides = AsyncMock(side_effect=scan)
        self.sorter._fresh_hover_frame = AsyncMock(return_value=np.zeros((360, 640, 3), dtype=np.uint8))
        self.sorter._read_gripper_pulse = AsyncMock(return_value=620)
        self.sorter._plan_drop = AsyncMock(return_value=(450, 450, 450, 450, 450))
        self.sorter._drop_to_side = AsyncMock(return_value=(True, None))
        move = AsyncMock(return_value=True)
        with patch("jubjub_robot.bin_sorter.bin_change_visible", return_value=True):
            ok, reason = await self.sorter.empty_with_approach(move)
        self.assertFalse(ok)
        self.assertEqual(reason, "left:marker_unconfirmed")
        move.assert_awaited_once()
        self.sorter._plan_drop.assert_awaited_once_with("right")
        self.sorter._drop_to_side.assert_awaited_once()
        self.assertFalse(self.sorter.bins["right"])
        self.assertTrue(self.sorter.bins["left"])

    def test_333_select_stable_tracks_up_to_150_cm(self):
        point = dict(seq=0, x=4., y=0.)
        for i, (distance, eligible) in enumerate(((1.01, True), (1.49, True), (1.5, True), (1.501, False))):
            for stamp in (10, 11):
                self.m.update_tracks([make_track(340+i, stamp=stamp, x=distance)])
            self.assertEqual(self.m._select_target(point) is not None, eligible)
        self.assertEqual(self.m.pick_distance_m, .30)

    def test_333_longer_radius_preserves_height_and_repeat_checks(self):
        point = dict(seq=0, x=4., y=0.)
        self.m.update_tracks([make_track(342, stamp=1, x=1.31, z=.16)])
        self.m.update_tracks([make_track(342, stamp=2, x=1.31, z=.12)])
        self.assertIsNone(self.m._select_target(point))
        self.m.update_tracks([make_track(342, stamp=3, x=1.31, z=.12)])
        self.assertEqual(self.m._select_target(point)["track_id"], 342)

    async def test_333_cache_while_approaching_and_clear_reference(self):
        active = make_track(2, x=.92, stamp=8)
        self.m._move_until_target = JubjubManager._move_until_target.__get__(self.m)
        async def move(*args):
            for stamp in (10, 11):
                self.m.update_tracks([make_track(3, x=1.24, y=-.45, stamp=stamp, material="general"),
                                      make_track(4, x=.95, stamp=stamp), active])
                if stamp == 10:
                    self.assertFalse(self.m.pending_tracks)
            self.assertEqual(set(self.m.pending_tracks), {3})
            self.m.update_tracks([])
            return NavigationResult.SUCCEEDED, None
        self.m._move_once = AsyncMock(side_effect=move)
        self.assertTrue(await self.m._approach_target(active, 0, label="approach"))
        self.assertIsNone(self.m._approach_reference)
        self.assertFalse(self.picker.picked)
        self.assertEqual(self.m._pop_pending_target(dict(seq=1, x=4., y=0.))["track_id"], 3)

    async def test_333_interrupted_approach_never_keeps_recording(self):
        active = make_track(2, x=.92)
        self.m._move_until_target = JubjubManager._move_until_target.__get__(self.m)
        async def fail(*args):
            self.m.user_pause_event.set()
            for stamp in (10, 11):
                self.m.update_tracks([make_track(3, x=1.2, y=-.45, stamp=stamp)])
            raise RuntimeError("no_reply")
        self.m._move_once = AsyncMock(side_effect=fail)
        with self.assertRaisesRegex(RuntimeError, "no_reply"):
            await self.m._approach_target(active, 0, label="approach")
        self.assertIsNone(self.m._approach_reference)
        self.assertFalse(self.m.pending_tracks)

    async def _run_333_outage(self, variant):
        from types import SimpleNamespace
        from unittest.mock import patch
        from jubjub_robot.collection_geometry import SCAN_PULSES
        node, manager, sorter = self.inputs, self.m, self.sorter
        node.manager = manager
        sorter.node = node
        manager.policy = SimpleNamespace(recovery_timeout_s=12.)
        clock = Mock()
        clock.monotonic.return_value = 0.
        node.lidar_received_at = 0.
        node.stop_monitor = SimpleNamespace(stopped=lambda since, now: now-since >= .5 or since == 0.)
        def reason():
            t = clock.monotonic()
            if t >= 2.5 and variant == "battery":
                return "low_battery"
            if variant == "timeout" or 0.4 < t < 6.4:
                return "lidar_unhealthy"
            return None
        node.motion_block_reason = reason
        node.motion_ready = lambda: reason() is None
        sorter._ensure_ros_io = Mock()
        sorter._servo_pub = Mock()
        sorter._servo_pub.get_subscription_count.return_value = 1
        sorter._read_positions = AsyncMock(return_value=(500,)*5 if variant=="servo" else SCAN_PULSES)
        sorter._read_gripper_pulse = AsyncMock(return_value=665)
        sorter._drop_active = variant == "slip"
        async def tick(dt):
            clock.monotonic.return_value += dt
            if variant != "stale":
                node.lidar_received_at = clock.monotonic.return_value
            if clock.monotonic.return_value >= 2.5:
                if variant == "drift":
                    node.odom_position["x"] = .04
                if variant == "stop":
                    manager.request_stop()
                if variant == "pause":
                    manager.user_pause_event.set()
        with patch("jubjub_robot.bin_sorter.time", clock), patch("jubjub_robot.bin_sorter.asyncio.sleep", new=tick):
            result = await sorter._move_steps((SCAN_PULSES, 1.3))
        return result, clock.monotonic.return_value, sorter._servo_pub.publish.call_count

    async def test_333_watchdog_recovers_without_reissuing_arm_goal(self):
        ok, elapsed, count = await self._run_333_outage("recover")
        self.assertTrue(ok)
        self.assertGreaterEqual(elapsed, 6.9)
        self.assertEqual(count, 1)
        self.assertFalse(self.sorter._motion_fault)
        self.assertGreaterEqual(self.sorter._read_positions.await_count, 2)

    async def test_333_sort_blocks_drift_stop_voltage_pause_timeout_servo_and_grip_loss(self):
        for variant in ("drift", "stop", "battery", "pause", "timeout", "servo", "slip", "stale"):
            with self.subTest(variant=variant):
                self.setUp()
                ok, elapsed, count = await self._run_333_outage(variant)
                self.assertFalse(ok)
                self.assertTrue(self.sorter._motion_fault)
                self.assertEqual(count, 0 if variant == "timeout" else 1)
                self.assertLess(elapsed, 15.)

    def test_325_floor_zone_margin_does_not_extend_arm(self):
        from jubjub_robot.bin_sorter import marker_assessment
        for x in (.3543, .3558, .360):
            raw, drop, reason = marker_assessment([(x, 0., .14)]*4)
            self.assertEqual(reason, "reach")
            self.assertIsNone(drop)  # Reposition the base; never move the paper target.
        self.assertEqual(marker_assessment([(.361, 0., .14)]*4)[2], "reach")
        samples = {0: [(.3201, -.2812, .1556)]*10, 3: [(.3558, .0048, .1743)]*10}
        self.assertEqual(marker_assessment(samples[0])[2], "reach")
        with self.assertRaisesRegex(RuntimeError, "drop_zones_reversed"):
            self.sorter._validate_visible_zones({}, samples)

    async def test_325_retry_match_boundary_and_other_objects(self):
        ref = make_track(10, 1, x=.26, material="general")
        for shift, retry, material, extra, expected in (
            (.16, False, "general", False, False), (.30, True, "general", False, True),
            (.301, True, "general", False, False), (.18, True, "plastic", False, False),
            (.18, True, "general", True, False), (.18, True, "general", False, True)):
            candidate = make_track(11, 2, x=.26+shift, material=material)
            self.m.latest_tracks = [candidate] + ([dict(candidate, track_id=12)] if extra else [])
            found = await self.m._observe_target(ref, timeout=.035, required_count=1,
                                                 side_retry=retry, allow_material_change=True)
            self.assertEqual(found is not None, expected, (shift, retry, material, extra))

    async def test_325_distant_retry_corrects_once_then_requires_fresh_depth(self):
        self.picker.verify_servos = AsyncMock(return_value=True)
        self.m._prepare_view = AsyncMock()
        ref = make_track(10, 10, x=.26, material="general")
        self.inputs.position = dict(x=0., y=0., yaw=0.)
        self.inputs.odom_position = dict(self.inputs.position)
        async def moved(point, **kw):
            self.inputs.position = dict(x=.04, y=-.14, yaw=kw["yaw"])
            self.inputs.odom_position = dict(self.inputs.position)
            return NavigationResult.SUCCEEDED, None
        self.m._move_until_target = moved
        self.m._approach_target = AsyncMock(return_value=True)
        shifted = make_track(11, 11, x=.42, material="general")
        self.m._observe_target = AsyncMock(side_effect=[shifted, None])
        self.assertIsNone(await self.m._side_retry_target(ref))
        self.m._approach_target.assert_awaited_once()
        self.assertTrue(self.m._observe_target.await_args_list[0].kwargs["side_retry"])
        self.assertNotIn("side_retry", self.m._observe_target.await_args_list[1].kwargs)
        self.assertEqual(self.m._observe_target.await_args_list[1].kwargs["required_count"], 2)

    async def test_side_retry_uses_fresh_distance_after_map_shift(self):
        self.inputs.position = dict(x=0., y=0., yaw=0.)
        self.inputs.odom_position = dict(self.inputs.position)
        self.picker.verify_servos = AsyncMock(return_value=True)
        self.m._prepare_view = AsyncMock()
        async def moved(point, **kw):
            self.inputs.position = dict(x=.12, y=-.07, yaw=kw["yaw"])
            self.inputs.odom_position = dict(x=.04, y=-.14, yaw=kw["yaw"])
            return NavigationResult.SUCCEEDED, None
        self.m._move_until_target = moved
        self.m._observe_target = AsyncMock(return_value=self.target)
        self.assertIs(await self.m._side_retry_target(self.target), self.target)
        self.m._observe_target.assert_awaited_once()

    async def test_retry_cannot_repeat_an_unsafe_or_absent_observation(self):
        self.picker.verify_servos = AsyncMock(return_value=True)
        self.m._prepare_view = AsyncMock()
        self.inputs.position = dict(x=0., y=0., yaw=0.)
        self.inputs.odom_position = dict(self.inputs.position)
        async def moved(point, **kw):
            self.inputs.position = dict(x=.04, y=-.14, yaw=kw["yaw"])
            self.inputs.odom_position = dict(self.inputs.position)
            return NavigationResult.SUCCEEDED, None
        self.m._move_until_target = moved
        self.m._observe_target = AsyncMock(return_value={**self.target,"odom_x":.14,"odom_y":-.09})
        self.assertIsNone(await self.m._side_retry_target(self.target))

    async def test_map_only_surface_cannot_inherit_old_odom_center(self):
        # No matching odom TF for the new surface. PickExecutor prefers odom if present.
        self.inputs.grasp_point = AsyncMock(return_value=({"x": .23, "y": .01, "z": .04}, .2, .05))
        self.m._pick_visual_status = AsyncMock(return_value="held")
        await self.m.handle_detection({**self.target, "odom_axis": .8})
        pick = self.picker.picked[0]
        self.assertEqual((pick["x"], pick["y"], pick["z"]), (.23, .01, .04))
        self.assertFalse({"odom_x", "odom_y", "odom_z", "odom_axis"}.intersection(pick))

    async def test_matching_odom_surface_replaces_old_center_and_axis(self):
        surface = dict(x=.23, y=.01, z=.04, odom_x=.235, odom_y=.01, odom_z=.04, odom_axis=.25)
        self.inputs.grasp_point = AsyncMock(return_value=(surface, .2, .05))
        self.m._pick_visual_status = AsyncMock(return_value="held")
        await self.m.handle_detection(self.target)
        pick = self.picker.picked[0]
        self.assertEqual(tuple(pick[k] for k in surface), tuple(surface.values()))

    async def test_persistent_arm_fault_blocks_further_patrol(self):
        self.picker.pick_result = (False, "arm_position_unconfirmed")
        with self.assertRaisesRegex(RuntimeError, "arm_position_unconfirmed"):
            await self.m.handle_detection(self.target)
        self.assertEqual(self.adapter.events[-1][0], "pick_result")
        self.assertTrue(self.m.stop_requested)
        self.assertFalse(self.picker.deposited)

    async def test_unverified_travel_pose_is_a_failure(self):
        self.sorter.record("plastic")
        self.sorter.scan_markers = AsyncMock(return_value={})
        self.sorter._calibrate_fk_offset = AsyncMock()
        self.sorter._move_steps = AsyncMock(side_effect=[True, True, False])
        with self.assertRaisesRegex(RuntimeError, "travel_pose_unconfirmed"):
            await self.sorter.empty_at_home()

    async def test_waypoint_mode_never_collects_on_return(self):
        self.m.waypoint_collection = True
        await self.m.return_home("completed")
        self.assertFalse(self.m._move_until_target.await_args.kwargs["allow_collection"])

    async def test_326_defer_collection_until_goal_accepted(self):
        self.m.waypoint_collection = False
        self.nav.awaiting_acceptance = True
        self.m._select_target = Mock(return_value=self.target)
        self.inputs.wait_stopped = AsyncMock(return_value=True)
        cancel = asyncio.Event()
        self.nav.cancel = AsyncMock(side_effect=cancel.set)
        async def leg(x, y):
            self.m.perception_updated.set()
            while self.m.perception_updated.is_set():
                await asyncio.sleep(0)
            self.m._select_target.assert_not_called()
            self.nav.cancel.assert_not_awaited()
            self.nav.awaiting_acceptance = False
            self.m.perception_updated.set()
            await cancel.wait()
            return NavigationResult.CANCELED
        self.nav.go_patrol = leg
        result, target = await asyncio.wait_for(
            self.m._own_move({"seq": 0, "x": 4., "y": 0.}, True, None, False), 1.)
        self.assertEqual(result, NavigationResult.CANCELED)
        self.assertIs(target, self.target)
        self.nav.cancel.assert_awaited_once()

    async def test_326_user_stop_still_cancels_pending_goal(self):
        self.nav.awaiting_acceptance = True
        self.inputs.wait_stopped = AsyncMock(return_value=True)
        cancel = asyncio.Event()
        self.nav.cancel = AsyncMock(side_effect=cancel.set)
        async def leg(x, y):
            self.m.request_stop("patrol_stop")
            await cancel.wait()
            return NavigationResult.CANCELED
        self.nav.go_patrol = leg
        result, target = await asyncio.wait_for(
            self.m._own_move({"seq": 0, "x": 4., "y": 0.}, True, None, False), 1.)
        self.assertEqual(result, NavigationResult.CANCELED)
        self.assertIsNone(target)
        self.nav.cancel.assert_awaited_once()

    async def test_delayed_cancel_cannot_reuse_an_old_target(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        task = asyncio.create_task(asyncio.sleep(0, result=NavigationResult.CANCELED))
        self.nav.cancel = AsyncMock()
        self.inputs.wait_stopped = AsyncMock(return_value=True)
        clock = SimpleNamespace(monotonic=Mock(side_effect=[0., 3., 3.7]))
        with patch("jubjub_robot.jubjub_manager.time", clock):
            self.assertEqual(await self.m._cancel_move(task, "collection"), NavigationResult.CANCELED)
        self.assertTrue(self.m._collection_reobserve_required)
        self.inputs.wait_stopped.assert_awaited_once()

    async def _late366(self, fresh, interrupt=None, absent=False):
        self.m.waypoint_collection = False
        self.m._select_target = Mock(return_value=self.target)
        cancel = asyncio.Event()
        async def leg(x, y):
            self.m.perception_updated.set()
            await cancel.wait()
            return NavigationResult.CANCELED
        self.nav.go_patrol = AsyncMock(side_effect=leg)
        async def finish(task, reason):
            self.m._collection_reobserve_required = True
            cancel.set()
            return await task
        self.m._cancel_move = AsyncMock(side_effect=finish)
        def begin():
            self.m.latest_tracks = []
            self.m.latest_candidates = []
        self.m._begin_observation = Mock(side_effect=begin)
        async def observe(reference, **kw):
            self.assertFalse(self.m.latest_tracks)
            self.assertFalse(self.m.latest_candidates)
            self.assertEqual(kw["required_count"], 2)
            if interrupt == "stop":
                self.m.request_stop()
            elif interrupt == "pause":
                self.m.user_pause_event.set()
            elif interrupt == "lidar":
                self.inputs.motion_ready = lambda: False
            return fresh
        self.m.latest_tracks = [self.target]
        self.m.latest_candidates = [{"old": True}]
        self.m._observe_target = AsyncMock(side_effect=observe)
        return await asyncio.wait_for(self.m._own_move(dict(seq=0, x=4., y=0.), True, None, False), .5)

    async def test_366_late_cancel_reacquires_fresh_target(self):
        fresh = dict(self.target, track_id=42, last_seen=dict(sec=12, nanosec=0))
        result, selected = await self._late366(fresh)
        self.assertEqual(result, NavigationResult.CANCELED)
        self.assertIs(selected, fresh)
        self.assertIsNot(selected, self.target)
        self.m._begin_observation.assert_called_once()

    async def test_366_missing_target_requests_patrol_restart(self):
        result, selected = await self._late366(None)
        self.assertEqual(result, NavigationResult.PAUSED)
        self.assertIsNone(selected)
        self.assertFalse(self.picker.picked)

    async def test_366_stop_pause_and_lidar_veto_reacquired_target(self):
        for interrupt in ("stop", "pause", "lidar"):
            with self.subTest(interrupt=interrupt):
                self.setUp()
                result, selected = await self._late366(self.target, interrupt)
                self.assertIsNone(selected)
                self.assertEqual(result, NavigationResult.CANCELED if interrupt == "stop" else NavigationResult.PAUSED)
                self.assertFalse(self.picker.picked)

    async def test_366_missing_target_continues_same_patrol_goal(self):
        await self._late366(None)
        self.m._move_until_target = JubjubManager._move_until_target.__get__(self.m)
        calls = []
        async def leg(point, allow_collection, yaw, returning):
            calls.append(dict(point))
            return (NavigationResult.PAUSED, None) if len(calls) == 1 else (NavigationResult.SUCCEEDED, None)
        self.m._move_once = leg
        goal = dict(seq=0, x=4., y=0.)
        result, selected = await asyncio.wait_for(self.m._move_until_target(goal, allow_collection=True), .5)
        self.assertEqual(result, NavigationResult.SUCCEEDED)
        self.assertIsNone(selected)
        self.assertEqual(calls, [goal, goal])
        self.assertFalse(self.picker.picked)

    async def test_367_sort_recovery_sends_heartbeat_during_stale_map(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from jubjub_robot.main import recovery_heartbeat_loop
        from jubjub_robot.jubjub_manager import RobotState
        self.m.state = RobotState.RETURNING
        self.m.pause_event.clear()
        self.sorter._recovery_deadline = 30.
        self.inputs.position = None
        adapter = SimpleNamespace(ready=True, send_recovery_heartbeat=AsyncMock())
        now = [0.]
        async def tick(dt):
            now[0] += dt
            if now[0] >= 16.:
                raise asyncio.CancelledError()
        with patch("jubjub_robot.main.time", SimpleNamespace(monotonic=lambda: now[0])), \
                patch("jubjub_robot.main.asyncio.sleep", new=tick):
            with self.assertRaises(asyncio.CancelledError):
                await recovery_heartbeat_loop(adapter, self.m)
        self.assertEqual(adapter.send_recovery_heartbeat.await_count, 8)
        self.assertIsNone(self.inputs.position)
        self.assertFalse(self.m.pause_event.is_set())

    async def test_367_sort_recovery_heartbeat_marker_clears_on_cancel_and_failure(self):
        for error in (asyncio.CancelledError(), RuntimeError("interrupted")):
            async def waiting():
                self.sorter._recovery_deadline = 30.
                raise error
            self.sorter._wait_sort_ready = waiting
            with self.assertRaises(type(error)):
                await self.sorter.wait_sort_ready()
            self.assertEqual(self.sorter._recovery_deadline, 0.)

    async def test_367_expired_sort_wait_does_not_keep_heartbeat_alive(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from jubjub_robot.main import recovery_heartbeat_loop
        adapter = SimpleNamespace(ready=True, send_recovery_heartbeat=AsyncMock())
        self.sorter._recovery_deadline = 9.
        async def end(_):
            raise asyncio.CancelledError()
        with patch("jubjub_robot.main.time", SimpleNamespace(monotonic=lambda: 10.)), \
                patch("jubjub_robot.main.asyncio.sleep", new=end):
            with self.assertRaises(asyncio.CancelledError):
                await recovery_heartbeat_loop(adapter, self.m)
        adapter.send_recovery_heartbeat.assert_not_awaited()

    def test_command_before_odom_moves_prevents_stop(self):
        from jubjub_robot.motion_stop import StopMonitor
        monitor = StopMonitor()
        for i in range(7):
            monitor.update(i+1, 10+i*.1, 0., 0., 0., 0., 0., 0.)
        self.assertTrue(monitor.stopped(10., 10.61))
        monitor.command(10.55, .12, 0., 0.)
        monitor.command(10.56, 0., 0., 0.)
        self.assertFalse(monitor.stopped(10., 10.61))


class BlockedCorridor(unittest.IsolatedAsyncioTestCase):
    """A failed intermediate leg must not loop across the switch to home in points mode."""

    def setUp(self):
        from types import SimpleNamespace as NS
        from jubjub_robot.navigator import Navigator
        self.nav = Navigator.__new__(Navigator)
        orient = NS(x=0., y=0., z=0., w=1.)
        origin = NS(position=NS(x=0., y=0.), orientation=orient)
        self.mask = NS(header=NS(frame_id="map"), data=[100, 0, 0, 0],
                       info=NS(width=2, height=2, resolution=1., origin=origin))
        self.nav.node = NS(position=dict(x=.35, y=.35, yaw=0.), keepout_mask=self.mask,
                           manager=NS(waypoint_collection=True, patrol_id=307), motion_ready=lambda: True)
        self.nav.through = NS(server_is_ready=lambda: True)
        self.nav.cancel_requested = False
        from geometry_msgs.msg import PoseStamped
        self.nav._pose = Mock(side_effect=lambda *_: PoseStamped())
        self.nav._send = AsyncMock(return_value=NavigationResult.FAILED)

    async def test_blocked_start_after_failure_does_not_repeat(self):
        for _ in range(3):
            result = await self.nav._patrol_leg(1.2, .35)
            self.assertEqual(result, NavigationResult.FAILED)
        self.nav._send.assert_awaited_once()

    async def test_clear_or_new_task_is_not_suppressed(self):
        await self.nav._patrol_leg(1.2, .35)
        self.mask.data[0] = 0
        await self.nav._patrol_leg(1.2, .35)
        self.mask.data[0] = 100
        self.nav.node.manager.patrol_id += 1
        await self.nav._patrol_leg(1.2, .35)
        self.assertEqual(self.nav._send.await_count, 3)

    async def test_changed_start_and_different_goal_are_not_suppressed(self):
        await self.nav._patrol_leg(1.2, .35)
        self.nav.node.position["x"] += .15
        await self.nav._patrol_leg(1.2, .35)
        await self.nav._patrol_leg(1.5, .35)
        self.assertEqual(self.nav._send.await_count, 3)

    async def test_cancel_is_not_a_failure(self):
        self.nav._send.return_value = NavigationResult.CANCELED
        await self.nav._patrol_leg(1.2, .35)
        await self.nav._patrol_leg(1.2, .35)
        self.assertEqual(self.nav._send.await_count, 2)

    async def test_ordinary_mode_is_unchanged(self):
        self.nav.node.manager.waypoint_collection = False
        await self.nav._patrol_leg(1.2, .35)
        await self.nav._patrol_leg(1.2, .35)
        self.assertEqual(self.nav._send.await_count, 2)

    async def test_block_expires_and_success_clears_it(self):
        await self.nav._patrol_leg(1.2, .35)
        pid, at, start, goal = self.nav._failed_legs[0]
        self.nav._failed_legs[0] = pid, at - 31., start, goal
        self.nav._send.return_value = NavigationResult.SUCCEEDED
        await self.nav._patrol_leg(1.2, .35)
        self.assertEqual(self.nav._failed_legs, [])
        self.assertEqual(self.nav._send.await_count, 2)
