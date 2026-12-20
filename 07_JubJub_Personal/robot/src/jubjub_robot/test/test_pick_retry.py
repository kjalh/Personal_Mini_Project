import asyncio
import math
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult
from jubjub_robot.server_adapter import ServerRejected


def track(track_id=1, stamp=1):
    return {
        "track_id": track_id, "class_id": 0, "class_name": "general",
        "material": "general", "confidence": .9, "bbox": [100, 100, 160, 160],
        "depth_m": .25, "depth_sample_ratio": .9, "observed": True,
        "last_seen": {"sec": stamp, "nanosec": 0},
        "x": .25, "y": 0.0, "z": .03,
    }


class Inputs:
    def __init__(self):
        self.position = {"x": 0.0, "y": 0.0, "yaw": 0.0}
        self.jpeg = b"frame"

    def ready(self):
        return True

    def motion_ready(self):
        return True

    def is_track_fresh(self, _stamp):
        return True

    async def grasp_point(self, _track):
        return None


class PickRetryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        camera = patch.object(JubjubManager, "_prepare_view", new_callable=AsyncMock)
        self.view = camera.start()
        self.addCleanup(camera.stop)

    def test_v2_prefers_closest_eligible_and_honors_detour_limit(self):
        inputs = Inputs()
        inputs.jpeg_received_at = inputs.tracks_received_at = time.monotonic()
        manager = JubjubManager(object(), inputs=inputs, pick_executor=Mock())
        manager.image_size = (640, 360)
        for stamp in (1, 2):
            manager.update_tracks([{**track(19, stamp), "x": .288},
                                   {**track(20, stamp), "x": .312}])
        for extra, budget, expected in ((.002, .154, 19), (.011, .154, 20), (.011, 3., 19)):
            with self.subTest(extra=extra, budget=budget):
                manager.max_detour_m = budget
                manager._collection_cost = lambda t, *_: .144 + (extra if t["track_id"] == 19 else 0)
                self.assertEqual(manager._select_target({"seq": 0})["track_id"], expected)

    async def test_nearby_confirmation_prefers_same_id_and_requires_two_updates(self):
        manager = JubjubManager(object(), inputs=Inputs(), pick_executor=Mock())
        task = asyncio.create_task(manager._confirm_for_pick(track(), 0))
        await asyncio.sleep(.02)
        manager.update_tracks([track(2, 2), track(1, 2)])
        await asyncio.sleep(.06)
        self.assertFalse(task.done())
        manager.update_tracks([track(2, 3), track(1, 3)])
        self.assertEqual(await asyncio.wait_for(task, 1), track(1, 3))

    async def test_corrects_once_only_and_requires_fresh_in_range_observations(self):
        for distance, advance, moves, picked in ((.357, .1, 2, True), (.357, 0, 2, False),
                                                 (.357, .02, 2, False), (.311, 0, 2, False),
                                                 (.311, .091, 2, True)):
            with self.subTest(distance=distance, advance=advance):
                self.view.reset_mock()
                inputs = Inputs()
                manager = JubjubManager(object(), inputs=inputs, pick_executor=Mock())
                target = {**track(), "x": distance}
                manager.latest_tracks = [target]
                manager.refine_target = AsyncMock(return_value=target)
                manager.handle_detection = AsyncMock()
                move_count = 0
                streams = []

                async def publish(first):
                    for stamp in (first, first + 1):
                        await asyncio.sleep(.065)
                        manager.update_tracks([{**target, "last_seen": {"sec": stamp, "nanosec": 0}}])

                async def move(goal, **kwargs):
                    nonlocal move_count
                    move_count += 1
                    self.assertEqual(kwargs["tracked"]["track_id"], 1)
                    if move_count == 2:
                        self.assertAlmostEqual(goal["x"], distance - .22)
                        inputs.position["x"] += advance
                    streams.append(asyncio.create_task(publish(move_count * 3)))
                    return NavigationResult.SUCCEEDED, None

                manager._move_until_target = move
                await asyncio.wait_for(manager._approach_and_pick(target, {"seq": 0, "x": 1., "y": 0.}), 2)
                await asyncio.gather(*streams)
                self.assertEqual(move_count, moves)
                self.assertEqual(manager.handle_detection.await_count, int(picked))
                self.assertEqual([c.args[0] for c in self.view.await_args_list],
                                 [True, False, True, False] if moves == 2 else [True, False])
                if picked:
                    self.assertEqual(manager.handle_detection.await_args.args[0]["last_seen"]["sec"], 7)

    async def test_detection_ack_gates_result_after_pick_and_deposit(self):
        for accepted in (True, False):
            with self.subTest(accepted=accepted):
                ack = asyncio.Event()
                deposited = asyncio.Event()

                async def report(kind, _data):
                    if kind == "detection":
                        await ack.wait()
                        if not accepted:
                            raise ServerRejected("detection rejected")

                async def deposit(_material):
                    deposited.set()
                    return True, None

                adapter = Mock(send_event=AsyncMock(side_effect=report))
                picker = Mock(pick=AsyncMock(return_value=(True, None)),
                              deposit=AsyncMock(side_effect=deposit))
                manager = JubjubManager(adapter, pick_executor=picker, inputs=Inputs())
                manager.latest_tracks = [track()]
                manager._pick_visual_status = AsyncMock(return_value="absent")
                task = asyncio.create_task(manager.handle_detection(track()))
                try:
                    await asyncio.wait_for(deposited.wait(), 1)
                    picker.pick.assert_awaited_once()
                    self.assertEqual([c.args[0] for c in adapter.send_event.await_args_list],
                                     ["detection"])
                    ack.set()
                    if accepted:
                        await asyncio.wait_for(task, 1)
                        detection, result = adapter.send_event.await_args_list
                        self.assertEqual(result.args[0], "pick_result")
                        self.assertEqual(result.args[1]["result"], "collected")
                        self.assertEqual(result.args[1]["detection_id"], detection.args[1]["detection_id"])
                    else:
                        with self.assertRaises(ServerRejected):
                            await asyncio.wait_for(task, 1)
                        adapter.send_event.assert_awaited_once()
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_patrol85_skips_clipped_views_and_can_select_a_fourth_candidate(self):
        inputs = Inputs()
        inputs.jpeg_received_at = inputs.tracks_received_at = time.monotonic()
        picker = type("Picker", (), {"ready": lambda self: True})()
        manager = JubjubManager(object(), inputs=inputs, pick_executor=picker)
        manager.image_size = (640, 360)
        point = {"seq": 0, "x": 1.0, "y": 0.0}
        for track_id, box in [(8, [486, 0, 639, 228]), (11, [0, 0, 129, 328])]:
            for stamp in (1, 2):
                manager.update_tracks([{**track(track_id, stamp), "bbox": box}])
                self.assertIsNone(manager._select_target(point))
        manager._observe_target = AsyncMock(return_value=None)
        for track_id in (8, 11, 12):
            manager.update_tracks([])
            await manager._approach_and_pick(track(track_id), point)
        bag = {**track(18, 8), "bbox": [320, 18, 449, 90]}
        manager.update_tracks([bag])
        self.assertIsNone(manager._select_target(point))
        manager.update_tracks([bag])
        self.assertIsNone(manager._select_target(point))
        manager.update_tracks([{**bag, "last_seen": {"sec": 9, "nanosec": 0}}])
        self.assertEqual(manager._select_target(point)["track_id"], 18)

        tray = {**track(12, 10), "material": "plastic", "confidence": .424}
        self.assertNotIn(12, manager.handled_tracks)
        manager.update_tracks([tray])
        manager.update_tracks([])
        manager.update_tracks([{**tray, "confidence": .569, "last_seen": {"sec": 11, "nanosec": 580000000}}])
        self.assertIsNone(manager._select_target(point))  # still cooling down
        manager.track_cooldowns[12] = time.monotonic() - .01
        self.assertEqual(manager._select_target(point)["track_id"], 12)

    async def test_failed_image_refinement_yields_until_the_candidate_changes(self):
        inputs = Inputs()
        picker = type("Picker", (), {"ready": lambda self: True})()
        manager = JubjubManager(object(), inputs=inputs, pick_executor=picker)
        manager.image_size = (640, 360)
        manager.enable_2d_candidate = True
        inputs.refine_candidate = AsyncMock(return_value=None)
        def image_candidate(stamp, x=100):
            return {"stamp": {"sec": stamp, "nanosec": 0}, "class_id": 0,
                    "class_name": "general", "bbox": [x, 80, x+50, 150],
                    "has_depth": False, "confidence": .8}
        manager.update_candidates([image_candidate(1)])
        manager.update_candidates([image_candidate(2)])
        await manager._approach_and_pick(manager._select_image_candidate(), {"seq": 0, "x": 1., "y": 0.})
        inputs.refine_candidate.assert_awaited_once()
        for stamp in range(3, 9):
            manager.update_candidates([image_candidate(stamp)])
            self.assertIsNone(manager._select_image_candidate())
        manager.update_candidates([image_candidate(9, 300)])
        manager.update_candidates([image_candidate(10, 300)])
        self.assertIsNotNone(manager._select_image_candidate())

    @unittest.skipUnless(hasattr(JubjubManager, "_box_near"), "local retry variant")
    def test_shifted_box_is_still_visible_near_original_place(self):
        self.assertTrue(JubjubManager._box_near([165, 100, 225, 160],
                                                [100, 100, 160, 160]))
        self.assertFalse(JubjubManager._box_near([350, 100, 410, 160],
                                                 [100, 100, 160, 160]))

    async def test_new_track_id_at_same_place_is_confirmed(self):
        manager = JubjubManager(object(), inputs=Inputs())
        manager.latest_tracks = [track()]

        async def observations():
            await asyncio.sleep(.06)
            manager.update_tracks([track(2, 2)])
            await asyncio.sleep(.06)
            manager.update_tracks([track(2, 3)])

        task = asyncio.create_task(observations())
        found = await manager._observe_target(track(), timeout=.8)
        await task
        self.assertEqual(found, track(2, 3))

    async def test_stationary_second_view_matches_the_selected_image_region(self):
        manager = JubjubManager(object(), inputs=Inputs())
        selected = [90, 80, 160, 150]
        other = {"class_id": 0, "confidence": .9, "bbox": [425, 80, 495, 150], "stamp": {"sec": 2, "nanosec": 0}}
        manager.enable_2d_candidate = True
        manager.pick_executor = Mock()
        manager.image_size = (640, 360)
        other.update(has_depth=False, class_name="general")
        manager.update_candidates([{**other, "bbox": selected, "stamp": {"sec": 1, "nanosec": 0}}])
        manager.update_candidates([other])
        self.assertIsNone(manager._select_image_candidate())
        manager.update_candidates([{**other, "bbox": selected, "stamp": {"sec": 3, "nanosec": 0}}])
        self.assertIsNone(manager._select_image_candidate())
        same = {**other, "bbox": [98, 85, 168, 155], "stamp": {"sec": 4, "nanosec": 0}}
        manager.update_candidates([same])
        self.assertEqual(manager._select_image_candidate(), same)

    async def test_target_lost_during_nav_cancel_is_reobserved_before_approach(self):
        picker = type("Picker", (), {"ready": lambda self: True})()
        manager = JubjubManager(object(), inputs=Inputs(), pick_executor=picker)
        original, replacement = track(12), track(15, 2)
        manager.latest_tracks = [{**original, "observed": False}]
        picker.pick = AsyncMock(return_value=(True, None))
        picker.deposit = AsyncMock(return_value=(True, None))
        manager.adapter = Mock(send_event=AsyncMock())
        manager._pick_visual_status = AsyncMock(return_value="held")
        task = asyncio.create_task(manager._approach_and_pick(original, {"seq": 1, "x": 1., "y": 0.}))
        for stamp in (2, 3, 4):
            await asyncio.sleep(.05)
            picker.pick.assert_not_awaited()
            manager.update_tracks([track(replacement["track_id"], stamp)])
        await asyncio.wait_for(task, .8)
        picker.pick.assert_awaited_once_with(track(15, 4), grasp_axis_map=None)
        self.assertEqual(manager.handled_tracks, {12, 15})

    async def test_approach_uses_nearby_id_when_selected_id_disappears(self):
        manager = JubjubManager(object(), pick_executor=Mock(), inputs=Inputs())
        original = track(7)
        manager.latest_tracks = [original]
        manager.handle_detection = AsyncMock()
        task = asyncio.create_task(manager._approach_and_pick(original, {"seq": 0, "x": 0., "y": 0.}))
        for stamp in (2, 3):
            await asyncio.sleep(.05)
            manager.handle_detection.assert_not_awaited()
            manager.update_tracks([track(6, stamp)])
        await asyncio.wait_for(task, .8)
        manager.handle_detection.assert_awaited_once_with(track(6, 3))

    async def test_two_yolo_frames_can_refine_but_need_new_3d_confirmation_for_pick(self):
        inputs = Inputs()
        inputs.refine_candidate = AsyncMock(return_value=track(-3, 3))
        manager = JubjubManager(object(), pick_executor=Mock(), inputs=inputs, enable_2d_candidate=True)
        manager.image_size = (640, 360)
        manager.handle_detection = AsyncMock()
        manager.confirm_timeout_s = .12
        for stamp in (2, 3):
            manager.update_candidates([{"class_id": 0, "class_name": "general", "confidence": .9,
                "has_depth": False, "bbox": [100, 100, 160, 160], "stamp": {"sec": stamp, "nanosec": 0}}])
        candidate = manager._select_image_candidate()
        self.assertIsNotNone(candidate)
        await manager._approach_and_pick(candidate, {"seq": 1, "x": .5, "y": 0.})
        inputs.refine_candidate.assert_awaited_once_with(candidate)
        manager.handle_detection.assert_not_awaited()

    async def _visual_status(self, confidences, *, held_at=(), stop=False):
        manager = JubjubManager(object(), inputs=Inputs())
        target = {**track(3), "class_id": 1, "class_name": "plastic", "material": "plastic"}
        frames = iter(enumerate(confidences))

        async def publish(_delay):
            frame = next(frames, None)
            if frame is None:
                if stop:
                    manager.request_stop()
                clock.monotonic.return_value = 3.0
                return
            index, confidence = frame
            manager.update_candidates([{
                **target, "track_id": 5, "stamp": {"sec": index, "nanosec": 0},
                "confidence": confidence, "has_depth": True,
                "depth_m": .15 if index in held_at else .25,
            }])

        with patch("jubjub_robot.jubjub_manager.time") as clock, \
                patch("jubjub_robot.jubjub_manager.asyncio.sleep", new=publish):
            clock.monotonic.return_value = 0.0
            return await manager._pick_visual_status(target)

    async def test_patrol306_cup_allows_retry_after_one_confidence_dip(self):
        scores = [.76, .83, .66, .78, .61, .73, .83, .69, .49, .82]
        self.assertEqual(await self._visual_status(scores), "present")
        self.assertEqual(await self._visual_status(scores, stop=True), "unknown")

    async def test_visual_retry_needs_recent_floor_evidence(self):
        for scores in ([.8, .8, .8, .8, .49], [.8, .8, .49, .8],
                       [.8, .8, .8, .49, .8, .49, .8]):
            with self.subTest(scores=scores):
                self.assertEqual(await self._visual_status(scores), "unknown")
        self.assertEqual(await self._visual_status([.8] * 5, held_at=(3,)), "unknown")

    async def test_visual_retry_keeps_consecutive_frame_rules(self):
        self.assertEqual(await self._visual_status([.8, .8]), "present")
        # Two weak detections in-place are not two empty camera frames.
        self.assertEqual(await self._visual_status([.8] * 4 + [.49, .49]), "unknown")
        self.assertEqual(await self._visual_status([.8] * 4 + [0., 0.]), "absent")
        self.assertEqual(await self._visual_status([.8], held_at=(0,)), "unknown")
        self.assertEqual(await self._visual_status([.8] * 6, held_at=(4, 5)), "held")

    @unittest.skipUnless(hasattr(JubjubManager, "_side_retry_target"), "local retry variant")
    async def test_side_goal_faces_target_and_requires_actual_movement(self):
        inputs = Inputs()

        class Navigator:
            def __init__(self, move):
                self.move = move
                self.goal = None

            async def go_to(self, x, y, yaw=None):
                self.goal = (x, y, yaw)
                if self.move:
                    inputs.position = {"x": x, "y": y, "yaw": yaw}
                return NavigationResult.SUCCEEDED

        for move, blocked in ((True, False), (False, False), (True, True)):
            with self.subTest(move=move, blocked=blocked):
                inputs.position = {"x": 0.0, "y": 0.0, "yaw": 0.0}
                navigator = Navigator(move)
                navigator.approach_allowed = lambda x, y: not blocked
                picker = type("Picker", (), {"ready": lambda self: True})()
                picker.verify_servos = AsyncMock(return_value=True)
                manager = JubjubManager(object(), navigator=navigator,
                                        pick_executor=picker, inputs=inputs)
                manager._observe_target = AsyncMock(return_value=track(2, 2))
                result = await manager._side_retry_target(track())
                if blocked:
                    self.assertIsNone(navigator.goal)
                    self.assertIsNone(result)
                    manager._observe_target.assert_not_awaited()
                    continue
                x, y, yaw = navigator.goal
                self.assertAlmostEqual(x, .04)
                self.assertAlmostEqual(y, -.14)
                self.assertAlmostEqual(yaw, math.atan2(.14, .21))
                self.assertEqual(result is not None, move)
                self.assertEqual(manager._observe_target.await_count, int(move))

    @unittest.skipUnless(hasattr(JubjubManager, "_side_retry_target"), "local retry variant")
    async def test_visible_target_gets_one_retry_before_deposit(self):
        inputs = Inputs()
        inputs.grasp_point = AsyncMock(return_value=({"x": .24, "y": .02, "z": .03}, math.pi / 4, .09))
        picker = type("Picker", (), {})()
        picker.ready = lambda: True
        picker.pick = AsyncMock(return_value=(True, None))
        picker.deposit = AsyncMock(return_value=(True, None))
        picker.move_gripper = AsyncMock(return_value=130)
        adapter = type("Adapter", (), {})()
        adapter.send_event = AsyncMock()
        manager = JubjubManager(adapter, pick_executor=picker, inputs=inputs)
        manager.latest_tracks = [track()]
        manager.refine_target = AsyncMock(return_value=track())
        manager._pick_visual_status = AsyncMock(side_effect=["present", "absent"])
        manager._side_retry_target = AsyncMock(return_value=track(2, 2))

        await manager.handle_detection(track())

        self.assertEqual(picker.pick.await_count, 2)
        picker.move_gripper.assert_awaited_once_with(130)
        for call in picker.pick.await_args_list:
            self.assertEqual(call.kwargs["grasp_axis_map"], math.pi / 4)
            self.assertEqual((call.args[0]["x"], call.args[0]["y"]), (.24, .02))
        picker.deposit.assert_awaited_once_with("general")
        self.assertEqual([call.args[0] for call in adapter.send_event.await_args_list],
                         ["detection", "pick_result"])
        self.assertEqual(adapter.send_event.await_args_list[-1].args[1]["result"], "collected")


if __name__ == "__main__":
    unittest.main()
