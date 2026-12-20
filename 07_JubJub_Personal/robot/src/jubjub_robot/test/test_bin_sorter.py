"""Unit tests for ArUco 2-bin sorting (ID 0: plastic/can, ID 3: general/glass)."""

import asyncio
import math
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np

from jubjub_robot.bin_sorter import (
    BIN_OF,
    DROP_HEIGHT_Z_M,
    MARKER_FOR_SIDE,
    MARKER_SIZE_M,
    MARKER_TO_DROP_M,
    MAX_ARM_REACH_M,
    MIN_DROP_Z_M,
    BinSorter,
    clamp_to_arm_reach,
    detect_markers_drop_points_cam,
    bin_change_visible,
    stable_drop_point,
    detect_bin_sweep_order,
)
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult


def render_synthetic_marker_image(
    marker_poses: list[tuple[int, np.ndarray, np.ndarray]],
    camera_matrix: np.ndarray,
    width: int = 640,
    height: int = 360,
    marker_size_m: float = MARKER_SIZE_M,
) -> np.ndarray:
    """Render flat DICT_4X4_50 markers onto a 640x360 image using exact projective warp."""
    canvas = np.full((height, width, 3), 235, dtype=np.uint8)
    aruco = cv2.aruco
    dic = aruco.getPredefinedDictionary(aruco.DICT_4X4_50)
    half = marker_size_m / 2.0
    obj_corners = np.array(
        [[-half, half, 0.0], [half, half, 0.0], [half, -half, 0.0], [-half, -half, 0.0]],
        dtype=np.float64,
    )
    src_corners = np.array([[0, 0], [199, 0], [199, 199], [0, 199]], dtype=np.float32)

    for mid, rvec, tvec in marker_poses:
        marker_gray = (
            aruco.generateImageMarker(dic, mid, 200)
            if hasattr(aruco, "generateImageMarker")
            else aruco.drawMarker(dic, mid, 200)
        )
        marker_bgr = cv2.cvtColor(marker_gray, cv2.COLOR_GRAY2BGR)
        proj, _ = cv2.projectPoints(obj_corners, rvec, tvec, camera_matrix, np.zeros(5))
        dst_corners = proj.reshape(4, 2).astype(np.float32)
        h_mat = cv2.getPerspectiveTransform(src_corners, dst_corners)
        warped = cv2.warpPerspective(marker_bgr, h_mat, (width, height))
        mask = cv2.warpPerspective(np.full((200, 200), 255, dtype=np.uint8), h_mat, (width, height))
        canvas[mask > 128] = warped[mask > 128]
    return canvas


class BinSorterTest(unittest.IsolatedAsyncioTestCase):
    def test_marker_requires_consistent_raw_positions(self):
        p = (.25, -.05, .14)
        self.assertIsNone(stable_drop_point([p]))
        self.assertIsNone(stable_drop_point([p, p, (.1, .05, .16)]))
        self.assertEqual(stable_drop_point([p, p, p, (.1, .05, .16)]), p)
        # Three unreachable depths would collapse to one on the reach boundary.
        self.assertIsNone(stable_drop_point([(x, 0, .14) for x in (.3, .4, .5)]))

    def test_color_beats_white_bin_rim_and_detects_residue(self):
        blank = np.full((360, 640, 3), 95, np.uint8)
        cv2.rectangle(blank, (120, 100), (195, 300), (235, 235, 235), -1)
        item = blank.copy()
        cv2.rectangle(item, (225, 110), (400, 315), (20, 150, 235), -1)
        self.assertEqual(detect_bin_sweep_order(item, "right")[0], "center")
        self.assertFalse(bin_change_visible(item, np.roll(item, -70, axis=1)))
        self.assertFalse(bin_change_visible(item, None))
        self.assertTrue(bin_change_visible(item, blank))

    async def test_drop_cycle_requires_feedback_but_no_after_image(self):
        image = np.full((360, 640, 3), 95, np.uint8)
        for pulses, reason in [(None, "gripper_feedback_unavailable"), (571, None)]:
            with self.subTest(pulses=pulses):
                sorter = BinSorter(node=None)
                sorter.record("general")
                sorter._move_steps = AsyncMock(return_value=True)
                sorter._calibrate_fk_offset = AsyncMock()
                sorter.scan_markers = AsyncMock(side_effect=[{}, {3: (.24, -.05, .15)}])
                sorter._fresh_hover_frame = AsyncMock(return_value=image)
                sorter._read_gripper_pulse = AsyncMock(return_value=pulses)
                sorter._plan_drop = AsyncMock(return_value=(500,) * 5)
                sorter._drop_to_side = AsyncMock(return_value=(True, None))
                self.assertEqual(await sorter.empty_at_home(), (reason is None, reason))
                self.assertEqual(sorter.bins["right"], ["general"] if reason else [])
                if reason is None:
                    self.assertEqual(sorter._fresh_hover_frame.await_count, 2)
                self.assertEqual(sorter._drop_to_side.await_count, int(pulses is not None))

    async def test_no_marker_never_closes_gripper(self):
        sorter = BinSorter(node=None)
        sorter.record("plastic")
        sorter._move_steps = AsyncMock(return_value=True)
        sorter._calibrate_fk_offset = AsyncMock()
        sorter.scan_markers = AsyncMock(return_value={})
        self.assertEqual(await sorter.empty_at_home(), (False, "left:marker_unconfirmed"))
        self.assertEqual(sorter._move_steps.await_count, 3)
        self.assertTrue(sorter.has_items())

    async def test_occluded_item_releases_over_bin_then_retries(self):
        blank = np.full((360, 640, 3), 100, np.uint8)
        item = blank.copy()
        cv2.rectangle(item, (225, 110), (400, 315), (20, 150, 235), -1)
        sorter = BinSorter(node=None)
        sorter.record("general")
        sorter._move_steps = AsyncMock(return_value=True)
        sorter._calibrate_fk_offset = AsyncMock()
        sorter.scan_markers = AsyncMock(return_value={3: (.24, -.05, .15)})
        # Before, occluded, restored after open, lifted.
        sorter._fresh_hover_frame = AsyncMock(side_effect=[item, blank, item, item])
        sorter._read_gripper_pulse = AsyncMock(side_effect=[571, 603])
        sorter._plan_drop = AsyncMock(return_value=(500,) * 5)
        sorter._drop_to_side = AsyncMock(return_value=(True, None))
        self.assertEqual(await sorter.empty_at_home(), (True, None))
        self.assertEqual(sorter._read_gripper_pulse.await_count, 2)
        sorter._drop_to_side.assert_awaited_once_with("right", (500,) * 5)
        self.assertFalse(sorter.has_items())

    async def test_hover_waits_for_a_new_sensor_timestamp(self):
        def frame(t):
            return SimpleNamespace(header=SimpleNamespace(stamp=SimpleNamespace(sec=0, nanosec=t)))
        clock = SimpleNamespace(now=lambda: SimpleNamespace(nanoseconds=3))
        sorter = BinSorter(node=SimpleNamespace(get_clock=lambda: clock))
        sorter._rgb_msg = frame(1)
        sorter._current_bgr_frame = lambda: sorter._rgb_msg.header.stamp.nanosec
        task = asyncio.create_task(sorter._fresh_hover_frame())
        await asyncio.sleep(.01)
        for timestamp in (1, 2):  # repeated, then a delayed image from before stop
            sorter._rgb_msg = frame(timestamp)
            await asyncio.sleep(.06)
            self.assertFalse(task.done())
        sorter._rgb_msg = frame(4)
        self.assertEqual(await task, 4)

    async def test_failed_alignment_or_stop_never_starts_sorting(self):
        from test_v2_collection_pipeline import FakeAdapter, FakeInputs, FakeNavigator, FakePickExecutor

        for alignment, stopped in [(NavigationResult.FAILED, True), (NavigationResult.SUCCEEDED, False)]:
            nav, inputs = FakeNavigator(), FakeInputs()
            nav.go_to = AsyncMock(return_value=alignment)
            inputs.wait_stopped = AsyncMock(return_value=stopped)
            sorter = BinSorter(node=None)
            sorter.record("general")
            sorter.empty_at_home = AsyncMock()
            manager = JubjubManager(FakeAdapter(), nav, FakePickExecutor(), inputs, bin_sorter=sorter)
            manager.home = {"x": 0., "y": 0.}
            manager._move_until_target = AsyncMock(return_value=(NavigationResult.SUCCEEDED, None))
            with self.assertLogs("jubjub_robot.jubjub_manager", level="ERROR"):
                await manager.return_home("completed")
            sorter.empty_at_home.assert_not_awaited()
            self.assertTrue(sorter.has_items())

    def test_detect_markers_drop_points_cam_recovers_id0_and_id3_3d_drop_centers(self):
        """Synthetic tilted 47-deg camera view of ID 0 & ID 3 recovers drop centers within 1 cm."""
        k = np.array([[560.0, 0.0, 320.0], [0.0, 560.0, 180.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        d = np.zeros(5, dtype=np.float64)

        # Marker lying flat viewed from ~47 deg above: rotate marker frame around X by -43 deg + 180 deg flip
        rx = np.deg2rad(137.0)
        rot = np.array(
            [[1.0, 0.0, 0.0], [0.0, math.cos(rx), -math.sin(rx)], [0.0, math.sin(rx), math.cos(rx)]],
            dtype=np.float64,
        )
        rvec, _ = cv2.Rodrigues(rot)
        t0 = np.array([0.11, 0.02, 0.45], dtype=np.float64)
        t3 = np.array([-0.11, 0.02, 0.45], dtype=np.float64)

        img = render_synthetic_marker_image([(0, rvec, t0), (3, rvec, t3)], k)
        pts = detect_markers_drop_points_cam(img, k, d)
        self.assertEqual(set(pts.keys()), {0, 3})

        local_drop = np.array([0.0, -MARKER_TO_DROP_M, DROP_HEIGHT_Z_M], dtype=np.float64)
        for mid, t_true in ((0, t0), (3, t3)):
            expected = rot @ local_drop + t_true
            err = math.dist(pts[mid], tuple(expected))
            self.assertLess(err, 0.012, f"marker {mid} drop 3D error too large: {err:.4f} m")

    def test_clamp_to_arm_reach_preserves_bearing_and_min_z(self):
        x, y, z = clamp_to_arm_reach((0.30, 0.30, 0.05))
        self.assertAlmostEqual(math.hypot(x, y), MAX_ARM_REACH_M, places=4)
        self.assertAlmostEqual(x, y, places=4)
        self.assertEqual(z, MIN_DROP_Z_M)

    def test_bin_mapping_matches_2bin_aruco_pdf(self):
        self.assertEqual(BIN_OF["plastic"], "left")
        self.assertEqual(BIN_OF["can"], "left")
        self.assertEqual(BIN_OF["general"], "right")
        self.assertEqual(BIN_OF["glass"], "right")
        self.assertEqual(MARKER_FOR_SIDE["left"], 0)
        self.assertEqual(MARKER_FOR_SIDE["right"], 3)

    async def test_geometry_separates_higher_travel_view_from_aruco_scan_view(self):
        from jubjub_robot.collection_geometry import DEPOSIT_LIFT_OUT_Z_M, SCAN_PULSES, TRAVEL_PULSES

        self.assertNotEqual(TRAVEL_PULSES, SCAN_PULSES)
        self.assertAlmostEqual(DEPOSIT_LIFT_OUT_Z_M, 0.04)

        moved = []

        class RecordSorter(BinSorter):
            async def _move_steps(self, *steps):
                moved.extend(target for target, _ in steps)
                return True

        sorter = RecordSorter(node=None, dry_run=True)
        sorter.record("plastic")
        ok, err = await sorter.empty_at_home()
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(moved[0], TRAVEL_PULSES)
        self.assertEqual(moved[-1], TRAVEL_PULSES)

    async def test_return_home_runs_bin_sorter_on_completed_and_user_return_only(self):
        """Completed and user-return trigger BinSorter.empty_at_home(); low_battery aborts skip."""
        from test_v2_collection_pipeline import FakeAdapter, FakeInputs, FakeNavigator, FakePickExecutor

        calls = []
        phases_seen = []

        class SpyBinSorter(BinSorter):
            async def empty_at_home(self, sides=None):
                calls.append({s: list(v) for s, v in self.bins.items()})
                phases_seen.append(manager.phase)
                self.clear()
                return True, None

        async def ok_move(point, **kwargs):
            return NavigationResult.SUCCEEDED, None

        # 1) Completed return with recorded items -> aligns to -X (pi) and runs sorter
        adapter = FakeAdapter()
        nav = FakeNavigator()
        sorter = SpyBinSorter(node=None, dry_run=True)
        sorter.record("plastic")
        sorter.record("general")
        manager = JubjubManager(adapter, nav, FakePickExecutor(), FakeInputs(), bin_sorter=sorter)
        manager.patrol_id = 164
        manager.home = {"x": 0.0, "y": 0.0}
        manager._move_until_target = ok_move
        await manager.return_home("completed")
        self.assertEqual(calls, [{"left": ["plastic"], "right": ["general"]}])
        self.assertEqual(phases_seen, ["sorting_bins"])
        self.assertEqual(len(nav.goals), 1)
        self.assertAlmostEqual(nav.goals[0][2], math.pi, places=4)
        self.assertFalse(sorter.has_items())
        self.assertEqual(adapter.events[-1], ("patrol_end", {"patrol_id": 164, "result": "completed"}))

        # 2) User-requested return (stopped, stop_reason=patrol_stop) -> runs sorter
        calls.clear()
        phases_seen.clear()
        sorter.record("can")
        manager.patrol_id = 165
        manager.home = {"x": 0.0, "y": 0.0}
        manager.request_stop("patrol_stop")
        await manager.return_home("stopped")
        self.assertEqual(calls, [{"left": ["can"], "right": []}])
        self.assertEqual(phases_seen, ["sorting_bins"])
        self.assertFalse(sorter.has_items())
        self.assertEqual(adapter.events[-1], ("patrol_end", {"patrol_id": 165, "result": "stopped"}))

        # 3) Aborted (low_battery) return -> skips sorting
        calls.clear()
        sorter.record("plastic")
        manager.patrol_id = 166
        manager.home = {"x": 0.0, "y": 0.0}
        manager.stop_event.clear()
        manager.request_stop("low_battery")
        await manager.return_home("aborted")
        self.assertEqual(calls, [])
        self.assertTrue(sorter.has_items())

    async def test_home_exclusion_and_oversized_bbox_skip_aruco_mat(self):
        """Patrol #295 05:45/06:05 regression: ignore ArUco mat inside 0.9m of home or >=50% bbox."""
        from test_v2_collection_pipeline import FakeAdapter, FakeInputs, FakeNavigator, FakePickExecutor, make_track

        inputs = FakeInputs()
        inputs.position = {"x": 0.6, "y": 0.0, "yaw": math.pi}
        inputs.odom_position = {"x": 0.6, "y": 0.0, "yaw": math.pi}
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), inputs)
        manager.home = {"x": 0.0, "y": 0.0}
        manager.image_size = (640, 360)

        aruco_card = make_track(88, 1, x=0.10, y=0.35, material="general", confidence=0.79, odom_x=0.10, odom_y=0.35)
        aruco_mat = make_track(81, 1, x=1.40, y=0.0, material="plastic", confidence=0.80, odom_x=1.40, odom_y=0.0)
        aruco_mat["bbox"] = [10, 10, 620, 350]
        far_trash = make_track(99, 1, x=1.30, y=0.0, material="plastic", confidence=0.85, odom_x=1.30, odom_y=0.0)
        far_trash["bbox"] = [280, 180, 360, 260]

        # Observe twice for stability
        for stamp_sec in (1, 2):
            for t in (aruco_card, aruco_mat, far_trash):
                t["last_seen"] = {"sec": stamp_sec, "nanosec": 0}
            manager.update_tracks([dict(aruco_card), dict(aruco_mat)])
        self.assertIsNone(manager._select_target({"seq": -1, "x": 0.0, "y": 0.0}))

        # Valid trash outside home zone (> 0.9m) and normal bbox is still selected
        for stamp_sec in (3, 4):
            t_ok = dict(far_trash)
            t_ok["last_seen"] = {"sec": stamp_sec, "nanosec": 0}
            manager.update_tracks([dict(aruco_card), dict(aruco_mat), t_ok])
        chosen = manager._select_target({"seq": -1, "x": 0.0, "y": 0.0})
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["track_id"], 99)

    def test_detect_bin_sweep_order_biases_toward_foreground_blob(self):
        from jubjub_robot.bin_sorter import detect_bin_sweep_order

        # Blue basket background (BGR: high B, low R)
        img_right_blob = np.full((360, 640, 3), (200, 120, 40), dtype=np.uint8)
        cv2.rectangle(img_right_blob, (400, 140), (490, 260), (240, 240, 240), -1)
        self.assertEqual(detect_bin_sweep_order(img_right_blob, "left"), ["front", "center", "rear"])
        self.assertEqual(detect_bin_sweep_order(img_right_blob, "right"), ["rear", "center", "front"])

        img_left_blob = np.full((360, 640, 3), (200, 120, 40), dtype=np.uint8)
        cv2.rectangle(img_left_blob, (150, 140), (235, 260), (240, 240, 240), -1)
        self.assertEqual(detect_bin_sweep_order(img_left_blob, "left"), ["rear", "center", "front"])

    async def test_empty_at_home_sweeps_on_empty_gripper_and_exits_early(self):
        from jubjub_robot.bin_sorter import BIN_PICK_SWEEP_PULSES

        pulses_seq = iter([661, 510, 661, 665, 662])
        picked_poses = []
        drops = []

        class SweepSorter(BinSorter):
            async def _move_steps(self, *steps):
                for target, _ in steps:
                    if target in BIN_PICK_SWEEP_PULSES["left"].values():
                        picked_poses.append(target)
                return True

            async def _read_gripper_pulse(self):
                return next(pulses_seq)

            async def _drop_to_side(self, side, drop_pulses):
                drops.append(side)
                return True, None

        sorter = SweepSorter(node=None, dry_run=True)
        sorter.record("plastic")
        sorter.record("can")
        ok, err = await sorter.empty_at_home()
        self.assertFalse(ok)
        self.assertEqual(err, "left:grasp_unconfirmed")
        self.assertEqual(len(sorter.bins["left"]), 1)
        # Item 1: center empty (661) -> front held (510) -> 1 drop.
        # Item 2: center/front/rear all empty (>660) -> stops early with no 2nd drop.
        self.assertEqual(drops, ["left"])
        self.assertEqual(len(picked_poses), 5)
        self.assertEqual(picked_poses[0], BIN_PICK_SWEEP_PULSES["left"]["center"])
        self.assertEqual(picked_poses[1], BIN_PICK_SWEEP_PULSES["left"]["front"])


if __name__ == "__main__":
    unittest.main()
