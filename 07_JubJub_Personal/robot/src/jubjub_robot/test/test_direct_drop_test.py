import asyncio
import math
import unittest
from unittest.mock import AsyncMock, Mock

from jubjub_robot.bin_sorter import (
    BOX_RELEASE,
    DROP_HEIGHT_Z_M,
    GRIPPER_CLOSE_PULSE,
    GRIPPER_OPEN_PULSE,
    BinSorter,
    box_marker_centers,
    drop_zone,
    front_box_approach_step,
    front_marker_drop_point,
    pan_pulses,
    shift_by_odom,
)
from jubjub_robot.collection_geometry import OBSERVE_PULSES, SCAN_PULSES, TRAVEL_PULSES
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult
from jubjub_robot.direct_drop_test import (
    DirectDropTester,
    StationaryManagerStub,
    _AlwaysStoppedMonitor,
    build_parser,
    format_marker_status,
    marker_id_for_material,
    resolve_marker_points,
    select_best_track,
    use_odom_without_map,
)


def _make_stub_node():
    node = Mock()
    node.manager = StationaryManagerStub()
    node.stop_monitor = _AlwaysStoppedMonitor()
    node.motion_ready.return_value = True
    node.motion_block_reason.return_value = None
    node.base_distance_for_track.return_value = 0.21
    node.grasp_point = AsyncMock(return_value=None)
    return node


class TestDirectDropHelpers(unittest.TestCase):
    def test_material_marker_mapping(self):
        self.assertEqual(marker_id_for_material("plastic"), 0)
        self.assertEqual(marker_id_for_material("can"), 0)
        self.assertEqual(marker_id_for_material("general"), 3)
        self.assertEqual(marker_id_for_material("glass"), 3)
        with self.assertRaises(ValueError):
            marker_id_for_material("unknown")

    def test_resolve_marker_points_floor_and_upright(self):
        samples = {
            0: [(0.23, 0.08, 0.13), (0.232, 0.081, 0.129), (0.229, 0.079, 0.131)],
            3: [(0.24, -0.09, 0.13), (0.241, -0.088, 0.131), (0.239, -0.091, 0.129)],
        }
        resolved, checks = resolve_marker_points(samples, {0, 3}, drop_z=0.15)
        self.assertEqual(set(resolved), {0, 3})
        self.assertAlmostEqual(resolved[0][2], 0.15)
        self.assertAlmostEqual(resolved[3][2], 0.15)
        self.assertIsNone(checks[0][2])
        self.assertIsNone(checks[3][2])

        upright_samples = {
            0: [(0.24, 0.07, BOX_RELEASE)] * 3,
            3: [(0.10, -0.05, BOX_RELEASE)] * 3,
        }
        u_resolved, u_checks = resolve_marker_points(upright_samples, {0, 3}, drop_z=BOX_RELEASE)
        self.assertEqual(set(u_resolved), {0})
        self.assertEqual(u_checks[3][2], "too_close")
        self.assertIn("너무 가까움", format_marker_status(3, *u_checks[3], mode="upright"))

    def test_resolve_marker_points_relaxed_clamps_bearing_and_ignores_z(self):
        samples = {
            0: [(0.323, 0.054, 0.231)] * 5,
            3: [(0.345, -0.106, 0.206)] * 5,
        }
        resolved, checks = resolve_marker_points(samples, {0, 3}, drop_z=DROP_HEIGHT_Z_M, relaxed=True)
        self.assertEqual(set(resolved), {0, 3})
        self.assertIsNone(checks[0][2])
        self.assertIsNone(checks[3][2])
        self.assertAlmostEqual(resolved[0][2], DROP_HEIGHT_Z_M)
        self.assertAlmostEqual((resolved[0][0] ** 2 + resolved[0][1] ** 2) ** 0.5, 0.275, places=3)
        self.assertAlmostEqual((resolved[3][0] ** 2 + resolved[3][1] ** 2) ** 0.5, 0.275, places=3)
        self.assertGreater(resolved[0][1], 0.0)
        self.assertLess(resolved[3][1], 0.0)

    def test_select_best_track_matches_markers_and_reach(self):
        tracks = [
            {"track_id": 1, "observed": True, "material": "general", "confidence": 0.92, "dist": 0.22},
            {"track_id": 2, "observed": True, "material": "plastic", "confidence": 0.85, "dist": 0.21},
            {"track_id": 3, "observed": True, "material": "can", "confidence": 0.99, "dist": 0.35},
            {"track_id": 4, "observed": False, "material": "plastic", "confidence": 0.99, "dist": 0.20},
        ]
        dist_fn = lambda t: t["dist"]
        self.assertEqual(select_best_track(tracks, {0}, base_distance_fn=dist_fn)["track_id"], 2)
        self.assertEqual(select_best_track(tracks, {0, 3}, base_distance_fn=dist_fn)["track_id"], 1)
        self.assertEqual(
            select_best_track(tracks, {0, 3}, base_distance_fn=dist_fn, forced_material="plastic")["track_id"], 2
        )

    def test_front_marker_drop_point_shifts_inward_into_box(self):
        pt = front_marker_drop_point((0.20, 0.0, 0.08), box_in_m=0.06, drop_z_m=BOX_RELEASE)
        self.assertIsNotNone(pt)
        self.assertAlmostEqual(pt[0], 0.26, places=3)
        self.assertAlmostEqual(pt[1], 0.0, places=3)
        self.assertAlmostEqual(pt[2], BOX_RELEASE, places=3)
        self.assertIsNone(front_marker_drop_point((-0.10, 0.0, 0.08)))

    def test_front_box_approach_step_bounds(self):
        # Already within 27.5 cm reach and >= 14 cm forward -> no base move needed
        self.assertIsNone(front_box_approach_step((0.24, 0.08, BOX_RELEASE)))
        # Too close (< 14 cm) -> straight reverse between 5 and 10 cm
        rev = front_box_approach_step((0.11, 0.02, BOX_RELEASE))
        self.assertIsNotNone(rev)
        self.assertEqual(rev[1], 0.0)
        self.assertTrue(-0.10 <= rev[0] <= -0.05)
        # Far (55 cm ahead, 12 cm left) -> forward/lateral step within [0.08, 0.195]
        fwd = front_box_approach_step((0.55, 0.12, BOX_RELEASE))
        self.assertIsNotNone(fwd)
        step_len = (fwd[0] ** 2 + fwd[1] ** 2) ** 0.5
        self.assertTrue(0.08 <= step_len <= 0.20)
        self.assertGreater(fwd[0], 0.0)
        # Out of 1.2 m approach range -> None
        self.assertIsNone(front_box_approach_step((1.50, 0.0, BOX_RELEASE)))

    def test_cli_parser_defaults(self):
        args = build_parser().parse_args([])
        self.assertEqual(args.mode, "front")
        self.assertAlmostEqual(args.marker_size, 0.05)
        self.assertAlmostEqual(args.box_in, 0.06)
        self.assertEqual(args.drop_offset, 0.0)
        self.assertIsNone(args.drop_z)
        self.assertFalse(args.drop_only)
        self.assertFalse(args.scan_only)
        self.assertFalse(args.relaxed)

    def test_bin_sorter_motion_allowed_with_stationary_stubs(self):
        node = _make_stub_node()
        tester = DirectDropTester(node, Mock(), mode="floor", dry_run=False)
        self.assertTrue(tester.sorter._motion_allowed())
        # Verify StopMonitor methods used by RobotInputs.on_odom / on_velocity do not raise.
        self.assertTrue(node.stop_monitor.update(100, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0))
        node.stop_monitor.command(1.0, 0.0, 0.0, 0.0)
        node.stop_monitor.invalidate()
        self.assertTrue(node.stop_monitor.stopped(0.0, 1.0))


class TestDirectDropFlow(unittest.IsolatedAsyncioTestCase):
    async def test_observe_and_pick_delegates_to_real_pick_executor(self):
        node = _make_stub_node()
        picker = Mock()
        picker.prepare_view = AsyncMock(return_value=True)
        picker.pick = AsyncMock(return_value=(True, None))
        picker.pick_contact = 510
        picker.move_gripper = AsyncMock(return_value=GRIPPER_OPEN_PULSE)

        node.grasp_point = AsyncMock(return_value=(
            {"x": 0.20, "y": 0.01, "z": 0.04, "odom_x": 0.20, "odom_y": 0.01, "odom_z": 0.04, "odom_axis": 0.2},
            0.2,
            0.05,
        ))

        tester = DirectDropTester(node, picker, mode="floor", dry_run=False)
        track = {
            "track_id": 7,
            "observed": True,
            "material": "plastic",
            "confidence": 0.91,
            "x": 0.21,
            "y": 0.0,
            "z": 0.04,
            "odom_x": 0.21,
            "odom_y": 0.0,
            "odom_z": 0.04,
        }

        async def feed_tracks():
            await asyncio.sleep(0.02)
            node.manager.update_tracks([track])
            await asyncio.sleep(0.06)
            node.manager.update_tracks([track])

        feeder = asyncio.create_task(feed_tracks())
        material = await tester.observe_and_pick({0, 3}, timeout_s=1.0)
        await feeder

        self.assertEqual(material, "plastic")
        picker.prepare_view.assert_awaited_once_with(True)
        node.grasp_point.assert_awaited_once_with(track)
        picker.pick.assert_awaited_once()
        called_target = picker.pick.await_args.args[0]
        self.assertAlmostEqual(called_target["odom_x"], 0.20)
        self.assertAlmostEqual(picker.pick.await_args.kwargs["grasp_axis_map"], 0.2)

    async def test_drop_at_point_uses_pick_executor_move_gripper_and_skips_side_bins(self):
        node = _make_stub_node()
        picker = Mock()
        picker.move_gripper = AsyncMock(return_value=GRIPPER_OPEN_PULSE)
        tester = DirectDropTester(node, picker, mode="floor", dry_run=False)

        moves = []

        async def record_move(*steps):
            moves.extend(step[0] for step in steps)
            return True

        tester.sorter._move_steps = record_move
        tester.solve_drop_ik = AsyncMock(return_value=(610, 460, 190, 180, 500))

        await tester.drop_at_point((0.23, 0.08, 0.13), (610, 410, 220, 200, 500))

        picker.move_gripper.assert_awaited_once_with(GRIPPER_OPEN_PULSE)
        self.assertEqual(moves[0], TRAVEL_PULSES)
        self.assertEqual(moves[-1], TRAVEL_PULSES)
        for pose in moves:
            self.assertNotIn(pose[0], (808, 192))

    async def test_hand_feed_uses_pick_executor_move_gripper(self):
        node = _make_stub_node()
        picker = Mock()
        picker.move_gripper = AsyncMock(side_effect=[GRIPPER_OPEN_PULSE, 500])
        tester = DirectDropTester(node, picker, mode="floor", dry_run=False)
        tester.sorter._move_steps = AsyncMock(return_value=True)

        await tester.hand_feed_object(wait_s=0.01)

        self.assertEqual(
            [call.args[0] for call in picker.move_gripper.await_args_list],
            [GRIPPER_OPEN_PULSE, GRIPPER_CLOSE_PULSE],
        )

    async def test_floor_mode_falls_back_to_observe_pose_when_marker_missing(self):
        node = _make_stub_node()
        tester = DirectDropTester(node, Mock(), mode="floor", dry_run=False)
        poses = []

        async def record_move(*steps):
            poses.extend(s[0] for s in steps)
            return True

        tester.sorter._move_steps = record_move
        tester.sorter._calibrate_fk_offset = AsyncMock(return_value=True)
        tester._scan_single_view = AsyncMock(side_effect=[
            ({}, {0: (0, None, "samples"), 3: (0, None, "samples")}),
            ({0: (0.22, 0.07, 0.13), 3: (0.22, -0.07, 0.13)}, {0: (3, (0.22, 0.07, 0.13), None), 3: (3, (0.22, -0.07, 0.13), None)}),
        ])

        found, _ = await tester.scan_aruco_targets({0, 3}, timeout_s=0.1)
        self.assertEqual(set(found), {0, 3})
        self.assertEqual(poses[:2], [SCAN_PULSES, OBSERVE_PULSES])

    async def test_bin_sorter_direct_drop_front_approaches_then_releases(self):
        node = _make_stub_node()
        sorter = BinSorter(node, dry_run=False)
        sorter.record("plastic")
        moves = []

        async def record_move(*steps):
            moves.extend(step[0] for step in steps)
            return True

        sorter._move_steps = record_move
        # First scan sees marker far (45 cm), second scan after reposition sees it in reach (24 cm).
        sorter._scan_front_marker = AsyncMock(side_effect=[
            (5, (0.45, 0.06, BOX_RELEASE), "reach"),
            (5, (0.24, 0.04, BOX_RELEASE), None),
        ])
        sorter._solve_direct_ik = AsyncMock(side_effect=[
            (560, 410, 210, 200, 500),  # drop
            (560, 460, 180, 170, 500),  # approach above box
        ])
        reposition = AsyncMock(return_value=True)

        ok, reason = await sorter.direct_drop_front("plastic", reposition=reposition)
        self.assertTrue(ok)
        self.assertIsNone(reason)
        reposition.assert_awaited_once()
        self.assertIn(GRIPPER_OPEN_PULSE, moves)
        self.assertEqual(moves[-1], TRAVEL_PULSES)
        self.assertEqual(sorter.bins["left"], [])

    async def test_direct_drop_front_restores_travel_pose_before_driving(self):
        sorter = BinSorter(_make_stub_node(), dry_run=False)
        log = []

        async def record_move(*steps):
            for target, _ in steps:
                log.append(target)
                if not isinstance(target, int):
                    sorter._expected_arm = target
            return True

        async def scan(*_args, **_kwargs):
            if "drive" in log:
                return 5, (0.24, 0.04, BOX_RELEASE), None
            sorter._expected_arm = SCAN_PULSES
            return 5, (0.45, 0.06, BOX_RELEASE), "reach"

        async def reposition(*_step):
            self.assertEqual(sorter._expected_arm, TRAVEL_PULSES)
            log.append("drive")
            return True

        sorter._move_steps = record_move
        sorter._scan_front_marker = scan
        sorter._solve_direct_ik = AsyncMock(return_value=(560, 410, 210, 200, 500))
        self.assertEqual(await sorter.direct_drop_front("can", reposition=reposition), (True, None))
        self.assertEqual(log[:2], [TRAVEL_PULSES, "drive"])

    async def _drop_after_losing_marker(self, travelled, *, fresh=True):
        node = _make_stub_node()
        # Robot faces map -X at home, so driving to the box lowers odom x.
        node.odom_position = {"x": 0.0, "y": 0.0, "yaw": math.pi}
        node.local_odom_ready.return_value = True
        sorter = BinSorter(node, dry_run=False)
        sorter._move_steps = AsyncMock(return_value=True)
        sorter._scan_front_marker = AsyncMock(side_effect=[
            (5, (0.45, 0.02, BOX_RELEASE), "reach"), (0, None, "samples"), (0, None, "samples")])
        sorter._solve_direct_ik = AsyncMock(return_value=(560, 410, 210, 200, 500))
        sorter._transfer_grip = AsyncMock(return_value=500)
        sorter.confirm_drop = AsyncMock(return_value="confirmed")

        async def reposition(*_step):
            node.odom_position = {"x": -travelled, "y": 0.0, "yaw": math.pi}
            node.local_odom_ready.return_value = fresh
            return True

        return sorter, await sorter.direct_drop_front("general", reposition=reposition)

    async def test_direct_drop_uses_last_sighting_when_marker_leaves_view(self):
        sorter, result = await self._drop_after_losing_marker(0.19)
        self.assertEqual(result, (True, None))
        x, y, _ = sorter._solve_direct_ik.await_args_list[0].args[0]
        self.assertAlmostEqual(x, 0.26)
        self.assertAlmostEqual(y, 0.02)

    async def test_direct_drop_finishes_two_steps_from_one_far_sighting(self):
        node = _make_stub_node()
        node.odom_position = {"x": 0.0, "y": 0.0, "yaw": math.pi}
        node.local_odom_ready.return_value = True
        sorter = BinSorter(node, dry_run=False)
        sorter._move_steps = AsyncMock(return_value=True)
        # The held item hides the marker at every view after the first one.
        sorter._scan_front_marker = AsyncMock(side_effect=[(5, (0.70, 0.0, BOX_RELEASE), "reach")]
                                              + [(0, None, "samples")] * 5)
        sorter._solve_direct_ik = AsyncMock(return_value=(560, 410, 210, 200, 500))
        sorter._transfer_grip = AsyncMock(return_value=500)
        sorter.confirm_drop = AsyncMock(return_value="confirmed")

        async def reposition(dx, dy):
            node.odom_position = {**node.odom_position, "x": node.odom_position["x"] - dx}
            return True

        self.assertEqual(await sorter.direct_drop_front("general", reposition=reposition), (True, None))
        x, _, _ = sorter._solve_direct_ik.await_args_list[0].args[0]
        self.assertTrue(0.14 <= x <= 0.285, x)

    async def test_direct_drop_keeps_item_when_memory_is_not_trustworthy(self):
        for travelled, fresh in ((0.19, False), (0.55, True)):
            sorter, result = await self._drop_after_losing_marker(travelled, fresh=fresh)
            self.assertEqual(result, (False, "right:marker_unconfirmed"))
            sorter._solve_direct_ik.assert_not_awaited()

    def test_shift_by_odom_handles_turns(self):
        start = {"x": 1.0, "y": 2.0, "yaw": math.pi / 2}
        turned = {"x": 1.0, "y": 2.1, "yaw": math.pi / 2 + math.radians(10)}
        x, y, _ = shift_by_odom((0.4, 0.0, 0.2), start, turned)
        self.assertAlmostEqual(x, 0.3 * math.cos(math.radians(10)))
        self.assertAlmostEqual(y, -0.3 * math.sin(math.radians(10)))
        self.assertIsNone(shift_by_odom((0.4, 0.0, 0.2), start, {**start, "yaw": 0.0}))

    async def test_front_scan_stops_at_first_view_with_marker(self):
        sorter = BinSorter(_make_stub_node(), dry_run=False)
        sorter._move_steps = AsyncMock(return_value=True)
        sorter._calibrate_fk_offset = AsyncMock(return_value=True)
        sorter.sample_front_markers = AsyncMock(side_effect=[{}, {}, {0: [(0.24, 0.05, BOX_RELEASE)] * 5}])
        count, point, reason = await sorter._scan_front_marker(0, box_in_m=0.06, drop_z_m=0.2, marker_size_m=0.05)
        self.assertEqual((count, point, reason), (5, (0.24, 0.05, 0.2), None))
        self.assertEqual([c.args[0][0] for c in sorter._move_steps.await_args_list],
                         [TRAVEL_PULSES, OBSERVE_PULSES, SCAN_PULSES])

    async def test_front_drop_backs_up_until_the_marker_is_visible(self):
        for clear, expected in ((True, (True, None)), (False, (False, "right:marker_unconfirmed"))):
            node = _make_stub_node()
            node.odom_position = {"x": 0.0, "y": 0.0, "yaw": math.pi}
            node.local_odom_ready.return_value = True
            node.manager.navigator = Mock()
            node.manager.navigator.drop_reverse_clear.return_value = clear
            sorter = BinSorter(node, dry_run=False)
            sorter._move_steps = AsyncMock(return_value=True)
            sorter._scan_front_marker = AsyncMock(side_effect=[
                (0, None, "samples"), (0, None, "samples"), (5, (0.26, 0.0, BOX_RELEASE), None)])
            sorter._solve_direct_ik = AsyncMock(return_value=(560, 410, 210, 200, 500))
            sorter._transfer_grip = AsyncMock(return_value=500)
            sorter.confirm_drop = AsyncMock(return_value="confirmed")
            reposition = AsyncMock(return_value=True)
            self.assertEqual(await sorter.direct_drop_front("general", reposition=reposition), expected)
            self.assertEqual([c.args for c in reposition.await_args_list], [(-.10, 0.0)] * (2 if clear else 0))

    async def _drop_beside_blocked_cell(self, limit_x, travel_ratio=1.0):
        """Replay patrol 7: home at map x -0.16 facing -X, box drop point 0.348 m ahead."""
        node = _make_stub_node()
        node.local_odom_ready.return_value = True
        node.odom_position = node.position = {"x": -0.16, "y": 0.0, "yaw": math.pi}
        node.manager.navigator = Mock(approach_allowed=lambda x, _y: x >= limit_x)
        sorter = BinSorter(node, dry_run=False)
        sorter._move_steps = AsyncMock(return_value=True)

        async def scan(*_args, **_kwargs):
            return 5, (0.348 + 0.16 + node.position["x"], 0.0, BOX_RELEASE), "reach"

        async def reposition(dx, _dy):
            node.odom_position = node.position = {**node.position, "x": node.position["x"] - dx * travel_ratio}
            return True

        sorter._scan_front_marker = scan
        sorter._solve_direct_ik = AsyncMock(return_value=(560, 410, 210, 200, 500))
        sorter._transfer_grip = AsyncMock(return_value=500)
        sorter.confirm_drop = AsyncMock(return_value="confirmed")
        return sorter, node, await sorter.direct_drop_front("general", reposition=reposition)

    async def test_blocked_cell_behind_goal_shortens_the_approach(self):
        for ratio in (1.0, 0.7):  # The base usually stops a little short of the goal.
            sorter, node, result = await self._drop_beside_blocked_cell(-0.265, ratio)
            self.assertEqual(result, (True, None))
            self.assertGreaterEqual(node.position["x"], -0.265)
            x, _, _ = sorter._solve_direct_ik.await_args_list[0].args[0]
            self.assertTrue(0.14 <= x <= 0.285, x)

    async def test_item_is_kept_when_the_box_stays_out_of_reach(self):
        sorter, node, result = await self._drop_beside_blocked_cell(-0.17)
        self.assertEqual(result, (False, "drop_approach_unconfirmed"))
        sorter._solve_direct_ik.assert_not_awaited()
        self.assertEqual(node.position["x"], -0.16)

    async def test_marker_seen_on_the_way_home_is_enough_to_drop(self):
        node = _make_stub_node()
        node.local_odom_ready.return_value = True
        node.odom_position = {"x": 0.6, "y": 0.0, "yaw": math.pi - 0.5}
        sorter = BinSorter(node, dry_run=False)

        async def seen(*_args, **_kwargs):
            await asyncio.sleep(0)
            # Box drop point fixed at odom (-0.25, 0), read while still turning toward it.
            pose = node.odom_position
            dx, dy = -0.25 - pose["x"], -pose["y"]
            c, s = math.cos(pose["yaw"]), math.sin(pose["yaw"])
            return {3: [(dx * c + dy * s, -dx * s + dy * c, BOX_RELEASE)]}

        sorter.sample_front_markers = seen
        sorter.start_marker_watch("general")
        for _ in range(40):
            await asyncio.sleep(.02)
            node.odom_position["x"] -= 0.005
        self.assertIsNotNone(sorter._return_sighting)
        node.odom_position = {"x": 0.0, "y": 0.0, "yaw": math.pi}
        sorter._move_steps = AsyncMock(return_value=True)
        sorter._scan_front_marker = AsyncMock(return_value=(0, None, "samples"))
        sorter._solve_direct_ik = AsyncMock(return_value=(560, 410, 210, 200, 500))
        sorter._transfer_grip = AsyncMock(return_value=500)
        sorter.confirm_drop = AsyncMock(return_value="confirmed")
        self.assertEqual(await sorter.direct_drop_front("general"), (True, None))
        self.assertIsNone(sorter._marker_watch)
        x, y, _ = sorter._solve_direct_ik.await_args_list[0].args[0]
        self.assertAlmostEqual(x, 0.25)
        self.assertAlmostEqual(y, 0.0)

    def test_map_lookup_uses_odom_only_when_map_is_missing(self):
        class Missing(Exception):
            pass

        def lookup(target, source, *_args):
            if "map" in (target, source) and not buffer.has_map or "gone" in (target, source):
                raise Missing
            return target, source

        buffer = Mock(has_map=False, lookup_transform=lookup)
        use_odom_without_map(buffer, Missing)
        self.assertEqual(buffer.lookup_transform("map", "cam", 1), ("odom", "cam"))
        self.assertEqual(buffer.lookup_transform("base", "map", 1), ("base", "odom"))
        with self.assertRaises(Missing):
            buffer.lookup_transform("base", "gone", 1)
        buffer.has_map = True
        self.assertEqual(buffer.lookup_transform("map", "cam", 1), ("map", "cam"))

    def test_marker_box_is_found_and_excluded(self):
        import cv2
        import numpy as np

        image = np.full((360, 640, 3), 160, np.uint8)
        self.assertEqual(box_marker_centers(image), [])
        marker = cv2.aruco.generateImageMarker(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50), 3, 80)
        image[90:210, 190:310] = 255
        image[110:190, 210:290] = marker[..., None]
        (u, v), = box_marker_centers(image)
        self.assertAlmostEqual(u, 249.5, delta=1.5)
        self.assertAlmostEqual(v, 149.5, delta=1.5)

        manager = JubjubManager(Mock(), direct_drop=True)
        track = {"material": "plastic", "x": 1.0, "y": 0.0, "z": 0.05}
        self.assertFalse(manager._is_excluded_target(track))
        self.assertTrue(manager._is_excluded_target({**track, "near_marker_box": True}))

    def test_drop_zone_separates_box_and_floor(self):
        drop = (0.24, 0.0, BOX_RELEASE)
        self.assertEqual(drop_zone((0.26, 0.02, 0.05), drop), "box")
        self.assertEqual(drop_zone((0.26, 0.20, 0.03), drop), "floor")
        self.assertEqual(drop_zone((0.26, 0.10, 0.05), drop), "box")  # wide side faces the robot
        self.assertEqual(drop_zone((0.38, 0.0, 0.03), drop), "floor")  # behind the 14 cm depth
        self.assertEqual(drop_zone((0.12, 0.0, 0.03), drop), "floor")
        self.assertIsNone(drop_zone((0.26, 0.14, 0.03), drop))   # on the side wall
        self.assertIsNone(drop_zone((0.26, 0.02, 0.30), drop))   # still in the gripper

    async def _check(self, before, after):
        node = _make_stub_node()
        sorter = BinSorter(node, dry_run=False)
        sorter._move_steps = AsyncMock(return_value=True)
        sorter._motion_allowed = lambda: True
        sorter.drop_zone_items = lambda *_a, **_k: after

        async def frames():
            while True:
                node.manager.update_tracks([])
                await asyncio.sleep(.01)

        feed = asyncio.create_task(frames())
        try:
            return await sorter.confirm_drop((0.24, 0.0, BOX_RELEASE), before, box_in_m=0.06)
        finally:
            feed.cancel()

    async def test_confirm_drop_needs_new_evidence(self):
        none, inside, beside = {"box": [], "floor": []}, (0.26, 0.0, 0.05), (0.26, 0.2, 0.03)
        self.assertEqual(await self._check(none, {"box": [inside], "floor": []}), "confirmed")
        self.assertEqual(await self._check(none, {"box": [], "floor": [beside]}), "missed")
        # The same old item in the box and the same litter beside it are not evidence.
        old = {"box": [inside], "floor": [beside]}
        self.assertEqual(await self._check(old, old), "unconfirmed")

    async def test_direct_drop_reports_item_lost_on_the_way(self):
        for pulse, seen, expected in ((500, "unconfirmed", "unconfirmed"), (665, "unconfirmed", "lost"),
                                      (665, "confirmed", "confirmed"), (500, "missed", "missed")):
            sorter = BinSorter(_make_stub_node(), dry_run=False)
            sorter._move_steps = AsyncMock(return_value=True)
            sorter._scan_front_marker = AsyncMock(return_value=(5, (0.24, 0.04, BOX_RELEASE), None))
            sorter._solve_direct_ik = AsyncMock(return_value=(560, 410, 210, 200, 500))
            sorter._transfer_grip = AsyncMock(return_value=pulse)
            sorter.confirm_drop = AsyncMock(return_value=seen)
            self.assertEqual(await sorter.direct_drop_front("can"), (True, None))
            self.assertEqual(sorter.last_drop_check, expected)

    async def test_manager_direct_drop_skips_deposit_and_calls_direct_drop_front_at_home(self):
        adapter = Mock(send_event=AsyncMock())
        inputs = _make_stub_node()
        inputs.ready.return_value = True
        inputs.is_track_fresh.return_value = True
        inputs.wait_stopped = AsyncMock(return_value=True)
        inputs.last_grasp_failure = None
        inputs.paired_pose.return_value = None
        inputs.battery_voltage = 12.0
        inputs.lidar_block_reason.return_value = None
        inputs.position = {"x": 2.0, "y": 0.0, "yaw": 0.0}
        inputs.odom_position = {"x": 2.0, "y": 0.0, "yaw": 0.0}
        inputs.jpeg = b"fakejpg"
        inputs.jpeg_received_at = 1e12

        picker = Mock()
        picker.ready.return_value = True
        picker.prepare_view = AsyncMock(return_value=True)
        picker.pick = AsyncMock(return_value=(True, None))
        picker.deposit = AsyncMock(return_value=(True, None))
        picker.arm_motion_unresolved = False

        sorter = BinSorter(inputs, dry_run=False)
        sorter.direct_drop_front = AsyncMock(return_value=(True, None))
        sorter.empty_with_approach = AsyncMock(return_value=(True, None))
        sorter.empty_at_home = AsyncMock(return_value=(True, None))

        navigator = Mock()
        navigator.plan.return_value = [(0.0, 0.0), (1.0, 0.0)]
        navigator.home_distance.return_value = 2.0
        navigator.go_to = AsyncMock(return_value=NavigationResult.SUCCEEDED)
        navigator.go_patrol = AsyncMock(return_value=NavigationResult.SUCCEEDED)

        manager = JubjubManager(
            adapter,
            navigator=navigator,
            pick_executor=picker,
            inputs=inputs,
            bin_sorter=sorter,
            direct_drop=True,
        )
        manager.patrol_id = 42
        manager.home = {"x": 0.0, "y": 0.0}
        manager.home_sort_yaw = None
        manager.points = [{"seq": 1, "x": 1.0, "y": 0.0}, {"seq": 2, "x": 2.0, "y": 0.0}]
        manager.enable_depth_refinement = False
        manager._confirm_post_lift_grip = AsyncMock(return_value=(True, None))
        manager._save_detection_image = AsyncMock(return_value=None)

        track = {
            "track_id": 9,
            "class_id": 0,
            "class_name": "plastic",
            "material": "plastic",
            "confidence": 0.9,
            "bbox": [100, 100, 160, 160],
            "depth_m": 0.22,
            "depth_sample_ratio": 0.9,
            "observed": True,
            "last_seen": {"sec": 1, "nanosec": 0},
            "x": 2.22,
            "y": 0.0,
            "z": 0.04,
            "odom_x": 2.22,
            "odom_y": 0.0,
            "odom_z": 0.04,
        }

        await manager.handle_detection(track)
        picker.pick.assert_awaited_once()
        picker.deposit.assert_not_awaited()
        self.assertEqual(manager._held_material, "plastic")
        self.assertFalse(manager._can_store("plastic"))
        self.assertFalse(manager._can_store("general"))

        # Return home calls direct_drop_front instead of empty_with_approach/empty_at_home
        async def clear_bin(*_args, **_kwargs):
            sorter.bins["left"].clear()
            sorter.last_drop_check = "missed"
            return True, None

        sorter.direct_drop_front.side_effect = clear_bin
        await manager.return_home("completed")
        sorter.direct_drop_front.assert_awaited_once()
        self.assertEqual(sorter.direct_drop_front.await_args.args[0], "plastic")
        sorter.empty_with_approach.assert_not_awaited()
        sorter.empty_at_home.assert_not_awaited()
        self.assertIsNone(manager._held_material)
        patrol_ends = [c.args for c in adapter.send_event.await_args_list if c.args[0] == "patrol_end"]
        # The item landed beside the box: end the patrol without claiming a verified drop.
        self.assertEqual(patrol_ends[-1][1]["result"], "stopped")
        self.assertEqual(manager.phase, "sort_partial")

        # A leftover inventory record must not start a sweep of baskets that do not exist.
        sorter.record("plastic")
        manager.patrol_id = 43
        manager.home = {"x": 0.0, "y": 0.0}
        await manager.return_home("completed")
        sorter.direct_drop_front.assert_awaited_once()
        sorter.empty_with_approach.assert_not_awaited()
        sorter.empty_at_home.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
