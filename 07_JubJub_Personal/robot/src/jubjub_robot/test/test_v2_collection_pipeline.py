"""Regression and behavior tests for JubJub Client v2.

Covers the 4-stage odom-based collection pipeline and real-world failure modes
found in 2026-12-07..2026-12-10 bag logs (Patrol 132, 145, 148, 154, and
2026-12-08 AMCL 0.40 m jump).
"""

import asyncio
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import yaml

from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult


def make_track(
    track_id=1,
    stamp=1,
    *,
    x=0.25,
    y=0.0,
    z=0.03,
    odom_x=None,
    odom_y=None,
    odom_z=None,
    material="plastic",
    confidence=0.92,
    depth_sample_ratio=0.88,
):
    return {
        "track_id": track_id,
        "class_id": 1,
        "class_name": material,
        "material": material,
        "confidence": confidence,
        "bbox": [120, 120, 180, 180],
        "depth_m": odom_x if odom_x is not None else x,
        "depth_sample_ratio": depth_sample_ratio,
        "observed": True,
        "last_seen": {"sec": stamp, "nanosec": 0},
        "x": x,
        "y": y,
        "z": z,
        "odom_x": x if odom_x is None else odom_x,
        "odom_y": y if odom_y is None else odom_y,
        "odom_z": z if odom_z is None else odom_z,
    }


class FakeAdapter:
    def __init__(self):
        self.events = []

    async def send_event(self, kind, data):
        self.events.append((kind, data))


class FakeInputs:
    def __init__(self, position=None, odom_position=None):
        self.position = position or {"x": 0.0, "y": 0.0, "yaw": 0.0}
        self.odom_position = odom_position or {"x": 0.0, "y": 0.0, "yaw": 0.0}
        self.jpeg = b"\xff\xd8fake-jpeg\xff\xd9"
        self.jpeg_received_at = time.monotonic()
        self.tracks_received_at = time.monotonic()
        self.battery_voltage = 11.2
        self.latest_plan = None
        self.latest_candidates = []
        self.refine_calls = 0

    def ready(self):
        return True

    def motion_ready(self):
        return True

    def motion_block_reason(self):
        return None

    async def wait_stopped(self, timeout=3.0):
        return True

    def is_track_fresh(self, _stamp):
        return True

    def candidate_for_track(self, _track):
        return None

    async def refine_candidate(self, _candidate):
        self.refine_calls += 1
        return None

    async def grasp_point(self, _track):
        return None


class FakePickExecutor:
    def __init__(self):
        self.views = []
        self.picked = []
        self.deposited = []
        self.gripper_moves = []
        self.pick_result = (True, None)

    def ready(self):
        return True

    async def verify_servos(self):
        return True

    async def prepare_view(self, observing):
        self.views.append(observing)
        return True

    async def move_gripper(self, pulse):
        self.gripper_moves.append(pulse)
        return pulse

    async def pick(self, track, grasp_axis_map=None):
        self.picked.append(track)
        return self.pick_result

    async def deposit(self, material):
        self.deposited.append(material)
        return True, None


class FakeNavigator:
    def __init__(self, on_go_to=None):
        self.goals = []
        self.on_go_to = on_go_to
        self.moving = False

    def ready(self):
        return True

    def home_distance(self, start, home):
        return 0.5

    async def go_to(self, x, y, yaw=None):
        self.goals.append((x, y, yaw))
        if self.on_go_to is not None:
            self.on_go_to(x, y, yaw)
        return NavigationResult.SUCCEEDED

    async def cancel(self):
        return None


class V2CollectionPipelineTest(unittest.IsolatedAsyncioTestCase):
    def test_patrol306_rejects_large_tracks_before_approach(self):
        owner = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), FakeInputs())
        owner.image_size = (640, 360)
        owner.camera_focal_px = (358.476, 358.476)
        point = {"seq": 0, "x": 1., "y": 0.}
        # Reconstruct #306 projected spans in metres at a common camera depth.
        for tid, w, h, z, expected in (
            (9, .222, .139, .118, False), (11, .180, .171, .139, False),
            (13, .293, .192, .131, False), (15, .288, .165, .134, False),
            (18, .273, .160, .049, False), (3, .173, .106, .066, True),
            (5, .150, .127, .028, True), (24, .265, .077, .060, True),
        ):
            with self.subTest(track=tid):
                for stamp in (1, 2):
                    track = make_track(tid, stamp, x=.50, z=z)
                    scale = 358.476 / track["depth_m"]
                    track["bbox"] = [100, 80, 100 + round(w * scale), 80 + round(h * scale)]
                    owner.update_tracks([track])
                self.assertEqual(owner._select_target(point) is not None, expected)

    def test_one_small_box_after_excluded_shoe_is_not_stable(self):
        owner = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), FakeInputs())
        owner.image_size = (640, 360)
        owner.camera_focal_px = (358.476, 358.476)
        owner.update_tracks([{**make_track(11, 1, x=.50, z=.13), "bbox": [120, 80, 249, 203]}])
        owner.update_tracks([make_track(11, 2, x=.50, z=.13)])
        self.assertIsNone(owner._select_target({"seq": 0, "x": 1., "y": 0.}))

    async def test_patrol306_conflicting_material_requires_grasp_surface(self):
        inputs = FakeInputs()
        picker = FakePickExecutor()
        adapter = FakeAdapter()
        owner = JubjubManager(adapter, FakeNavigator(), picker, inputs)
        owner._pick_visual_status = AsyncMock(return_value="held")
        # No camera calibration here. The close-up check must work independently.
        reference = make_track(15, 1, material="glass", confidence=.64)
        owner.update_tracks([{**make_track(18, 2, material="can", confidence=.49), "class_id": 2}])
        target = await owner._observe_target(
            reference, min_confidence=.4, required_count=1, allow_material_change=True, timeout=.2,
        )
        self.assertEqual(target["material"], "glass")
        self.assertTrue(target["material_changed"])
        await owner.handle_detection(target)
        self.assertFalse(picker.picked)
        self.assertEqual(adapter.events[-1][1]["reason"], "material_change_no_grasp_surface")
        inputs.grasp_point = AsyncMock(return_value=({"x": .25, "y": 0., "z": .04}, 0., .055))
        await owner.handle_detection({**target, "track_id": 19})
        self.assertEqual(len(picker.picked), 1)

    async def test_patrol305_failed_route_does_not_spend_full_detour(self):
        nav = FakeNavigator()
        owner = JubjubManager(FakeAdapter(), nav, FakePickExecutor(), FakeInputs())
        target = make_track(313, x=-.70)
        point = {"seq": 0, "x": 4., "y": 0.}
        owner.update_tracks([target])
        self.assertAlmostEqual(owner._collection_cost(target, point, owner.inputs.position), .96)
        nav.approach_allowed = lambda x, y: False
        await owner._approach_and_pick(target, point)
        self.assertEqual(nav.goals, [])
        self.assertEqual(owner.detour_used_m, 0)
        self.assertEqual(owner._collection_cost(make_track(x=-.25), point, owner.inputs.position), 0)

    async def test_patrol305_nearby_target_gets_one_budgeted_correction(self):
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), FakeInputs())
        manager.detour_used_m = 2.89
        manager._observe_target = AsyncMock(side_effect=[make_track(358, 2, x=.32), make_track(358, 4, x=.22)])
        manager._approach_target = AsyncMock(return_value=True)
        self.assertIsNotNone(await manager._confirm_for_pick(make_track(358, 1), 0))
        manager._approach_target.assert_awaited_once()
        self.assertAlmostEqual(manager.detour_used_m, 2.99)
        manager._observe_target = AsyncMock(return_value=make_track(358, 5, x=.32))
        self.assertIsNone(await manager._confirm_for_pick(make_track(358, 4), 0))
        manager._approach_target.assert_awaited_once()

    async def test_patrol305_observed_neighbor_precedes_resuming_motion(self):
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), FakeInputs())
        manager.image_size = (640, 360)
        lost = make_track(346, 1, x=.377)
        for sec in (2, 3):
            manager.update_tracks([make_track(344, sec, x=.80, material="can")])
        manager._observe_target = AsyncMock(return_value=None)
        point = {"seq": 1, "x": 1., "y": 0.}
        await manager._approach_and_pick(lost, point)
        self.assertIn(344, manager.pending_tracks)
        manager._approach_and_pick = AsyncMock()
        await manager._collect_pending_targets(point)
        manager._approach_and_pick.assert_awaited_once()
        self.assertEqual(manager._approach_and_pick.await_args.args[0]["track_id"], 344)

    async def test_same_id_must_not_jump_to_a_desk_leg(self):
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), FakeInputs())
        original = make_track(316, 1, x=.62)
        task = asyncio.create_task(manager._observe_target(original, timeout=.12, required_count=1))
        await asyncio.sleep(.01)
        manager.update_tracks([make_track(316, 2, x=.22)])
        self.assertIsNone(await task)

    async def test_patrol154_32_4cm_with_14cm_amcl_map_shift_reapproaches_and_picks(self):
        """Patrol 154 exact failure: 32.4 cm + 14.3 cm map shift (1.5 cm odom shift).

        v1 failed confirmation on map 12 cm check AND skipped 32.4 cm due to 8 cm deadzone.
        v2 must confirm in odom, re-approach once to 22 cm standoff, and pick + deposit.
        """
        inputs = FakeInputs()
        adapter = FakeAdapter()
        picker = FakePickExecutor()
        manager = None

        def on_go_to(x, y, _yaw):
            # Simulate robot moving forward to ~22 cm standoff from target at odom x=0.324.
            inputs.position = {"x": x, "y": y, "yaw": 0.0}
            inputs.odom_position = {"x": 0.104, "y": 0.0, "yaw": 0.0}

        nav = FakeNavigator(on_go_to=on_go_to)
        manager = JubjubManager(adapter, nav, picker, inputs)
        manager.patrol_id = 154
        manager.confirm_timeout_s = 0.6

        # Initial track seen before approach (map ~0.324, odom 0.324)
        initial = make_track(1, stamp=10, x=0.324, y=0.0, odom_x=0.324, odom_y=0.0)

        async def feed_observations():
            # Wait for 1st camera observe tilt (prepare_view(True))
            while picker.views.count(True) < 1:
                await asyncio.sleep(0.01)
            # First observe phase: AMCL shifted map by +0.143 m, odom only shifted +0.015 m (still 0.324 m away).
            for s in (11, 12):
                manager.update_tracks([make_track(1, stamp=s, x=0.324, y=0.143, odom_x=0.324, odom_y=0.015)])
                await asyncio.sleep(0.03)
            # Wait until re-approach finishes and 2nd camera observe tilt completes
            while picker.views.count(True) < 2:
                await asyncio.sleep(0.01)
            for s in (13, 14):
                manager.update_tracks([make_track(1, stamp=s, x=0.324, y=0.143, odom_x=0.324, odom_y=0.015)])
                await asyncio.sleep(0.03)
            # After pick: object absent for 2 visual frames -> deposit!
            while len(picker.picked) < 1:
                await asyncio.sleep(0.01)
            for _ in range(3):
                manager.update_candidates([])
                await asyncio.sleep(0.03)

        feeder = asyncio.create_task(feed_observations())
        try:
            confirmed = await manager._confirm_for_pick(initial, seq=1)
            self.assertIsNotNone(confirmed)
            self.assertEqual(len(nav.goals), 1)
            self.assertAlmostEqual(manager._distance_to(confirmed), 0.2205, places=3)

            await manager.handle_detection(confirmed)
            self.assertEqual(len(picker.picked), 1)
            self.assertEqual(picker.deposited, ["plastic"])
            self.assertIn(1, manager.handled_tracks)
        finally:
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)

    async def test_reassigned_id_at_32_4cm_still_reapproaches(self):
        """v1 returned reassigned ID directly without re-approaching; v2 must re-approach."""
        inputs = FakeInputs()
        adapter = FakeAdapter()
        picker = FakePickExecutor()

        def on_go_to(x, y, _yaw):
            inputs.position = {"x": x, "y": y, "yaw": 0.0}
            inputs.odom_position = {"x": 0.104, "y": 0.0, "yaw": 0.0}

        nav = FakeNavigator(on_go_to=on_go_to)
        manager = JubjubManager(adapter, nav, picker, inputs)
        manager.confirm_timeout_s = 0.6

        initial = make_track(1, stamp=10, x=0.324, y=0.0, odom_x=0.324, odom_y=0.0)

        async def feed():
            while picker.views.count(True) < 1:
                await asyncio.sleep(0.01)
            # ID changed from 1 -> 7, odom shifted only 2 cm
            for s in (11, 12):
                manager.update_tracks([make_track(7, stamp=s, x=0.324, y=0.02, odom_x=0.324, odom_y=0.02)])
                await asyncio.sleep(0.03)
            while picker.views.count(True) < 2:
                await asyncio.sleep(0.01)
            for s in (13, 14):
                manager.update_tracks([make_track(7, stamp=s, x=0.324, y=0.02, odom_x=0.324, odom_y=0.02)])
                await asyncio.sleep(0.03)

        feeder = asyncio.create_task(feed())
        try:
            confirmed = await manager._confirm_for_pick(initial, seq=1)
            self.assertIsNotNone(confirmed)
            self.assertEqual(confirmed["track_id"], 7)
            self.assertEqual(len(nav.goals), 1)
            self.assertLessEqual(manager._distance_to(confirmed), 0.30)
        finally:
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)

    async def test_amcl_40cm_map_jump_does_not_block_in_range_odom_pick(self):
        """2026-12-08 AMCL 0.40 m jump: odom distance stays 0.25 m, pick must proceed."""
        inputs = FakeInputs(
            position={"x": 0.024, "y": 0.633, "yaw": 0.0},  # jumped 0.40 m in map!
            odom_position={"x": 0.0, "y": 0.0, "yaw": 0.0},
        )
        adapter = FakeAdapter()
        picker = FakePickExecutor()
        manager = JubjubManager(adapter, FakeNavigator(), picker, inputs)
        manager.patrol_id = 88

        # Track map coord is stale (-0.024, 0.229) -> 0.41 m away in map, but 0.25 m in odom!
        target = make_track(1, stamp=20, x=-0.024, y=0.229, odom_x=0.25, odom_y=0.0, odom_z=0.02)

        async def feed_absent():
            while len(picker.picked) < 1:
                await asyncio.sleep(0.02)
            for _ in range(3):
                manager.update_candidates([])
                await asyncio.sleep(0.06)

        feeder = asyncio.create_task(feed_absent())
        try:
            await manager.handle_detection(target)
            self.assertEqual(len(picker.picked), 1)
            self.assertEqual(picker.deposited, ["plastic"])
        finally:
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)

    def test_selects_closest_target_first(self):
        """Patrol 145: cup at 0.42 m must beat package at 0.66 m even if package has lower detour."""
        inputs = FakeInputs()
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), inputs)
        manager.image_size = (640, 480)
        for s in (1, 2):
            manager.update_tracks([
                make_track(4, stamp=s, x=0.42, y=0.08, odom_x=0.42, odom_y=0.08),
                make_track(5, stamp=s, x=0.66, y=0.0, odom_x=0.66, odom_y=0.0),
            ])
        selected = manager._select_target({"seq": 1, "x": 2.0, "y": 0.0})
        self.assertIsNotNone(selected)
        self.assertEqual(selected["track_id"], 4)

    async def test_2d_candidate_and_onnx_refine_disabled_by_default(self):
        """Default v2 must never trigger 2D candidate guesses or 5 s ONNX refine stalls."""
        inputs = FakeInputs()
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), inputs)
        manager.image_size = (640, 480)
        cand = {
            "stamp": {"sec": 1, "nanosec": 0},
            "frame_id": "cam",
            "bbox": [100, 100, 160, 160],
            "class_id": 1,
            "class_name": "plastic",
            "confidence": 0.9,
            "depth_sample_ratio": 0.0,
            "has_depth": False,
        }
        manager.update_candidates([cand])
        manager.update_candidates([{**cand, "stamp": {"sec": 2, "nanosec": 0}}])
        self.assertIsNone(manager._select_image_candidate())

        low_ratio = make_track(1, stamp=3, depth_sample_ratio=0.4)
        out = await manager.refine_target(low_ratio)
        self.assertEqual(out, low_ratio)
        self.assertEqual(inputs.refine_calls, 0)

    def test_failed_target_uses_cooldown_not_permanent_block(self):
        """Confirm/approach failures use cooldown instead of permanent handled_tracks."""
        inputs = FakeInputs()
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), inputs)
        manager.image_size = (640, 480)
        manager.cooldown_s = 0.05
        for s in (1, 2):
            manager.update_tracks([make_track(9, stamp=s, x=0.5, y=0.0)])

        manager._mark_cooldown(9)
        self.assertNotIn(9, manager.handled_tracks)
        self.assertIsNone(manager._select_target({"seq": 1, "x": 2.0, "y": 0.0}))

        time.sleep(0.07)
        selected = manager._select_target({"seq": 1, "x": 2.0, "y": 0.0})
        self.assertIsNotNone(selected)
        self.assertEqual(selected["track_id"], 9)

    async def test_diagonal_side_retry_preserved_when_target_still_visible(self):
        """If first pick misses (target still visible), run 1 diagonal side retry then deposit."""
        inputs = FakeInputs()
        adapter = FakeAdapter()
        picker = FakePickExecutor()
        manager = JubjubManager(adapter, FakeNavigator(), picker, inputs)
        manager.patrol_id = 160

        target = make_track(3, stamp=10, x=0.25, y=0.0, odom_x=0.25, odom_y=0.0)
        retry_track = make_track(3, stamp=15, x=0.24, y=0.01, odom_x=0.24, odom_y=0.01)
        manager._side_retry_target = AsyncMock(return_value=retry_track)

        statuses = iter(["present", "absent"])
        manager._pick_visual_status = AsyncMock(side_effect=lambda _t: next(statuses))

        await manager.handle_detection(target)
        manager._side_retry_target.assert_awaited_once()
        self.assertEqual(len(picker.picked), 2)
        self.assertEqual(picker.deposited, ["plastic"])
        self.assertIn(3, manager.handled_tracks)

    def test_teb_v2_config_and_launch_defaults(self):
        """Verify func_jubjub patrol TEB restoration, 5 cm / 20 deg pick checker, and 4 Hz launch."""
        pkg = Path(__file__).resolve().parents[1]
        teb = yaml.safe_load((pkg / "config" / "nav2_controller_teb_v2.yaml").read_text(encoding="utf-8"))
        params = teb["controller_server"]["ros__parameters"]
        self.assertEqual(params["progress_checker"]["required_movement_radius"], 0.05)
        self.assertEqual(params["progress_checker"]["movement_time_allowance"], 10.0)
        self.assertEqual(params["pick_goal_checker"]["xy_goal_tolerance"], 0.05)
        self.assertEqual(params["pick_goal_checker"]["yaw_goal_tolerance"], 0.35)
        fp = params["FollowPath"]
        self.assertEqual(fp["angular_dist_threshold"], 0.8)
        self.assertEqual(fp["forward_sampling_distance"], 0.3)
        self.assertEqual(fp["max_global_plan_lookahead_dist"], 1.05)
        self.assertEqual(fp["footprint_model"]["radius"], 0.15)
        self.assertEqual(fp["min_obstacle_dist"], 0.05)
        self.assertAlmostEqual(fp["footprint_model"]["radius"] + fp["min_obstacle_dist"], 0.20)
        self.assertNotIn("max_vel_y", fp)

        detector_text = (pkg / "jubjub_robot" / "trash_detector.py").read_text(encoding="utf-8")
        self.assertIn("if request.plan_grasp and not request.include_map:", detector_text)
        self.assertIn("choose_grasp(measured, measured_valid, bbox, info.k, bgr=bgr)", detector_text)

        launch_text = (pkg / "launch" / "jubjub_robot.launch.py").read_text(encoding="utf-8")
        self.assertIn('DeclareLaunchArgument("max_hz", default_value="4.0"', launch_text)
        nav_launch_text = (pkg / "launch" / "nav2_keepout.launch.py").read_text(encoding="utf-8")
        self.assertIn("nav2_controller_teb_v2.yaml", nav_launch_text)

    # ------------------------------------------------------------------
    # Patrol #155 2nd-round regressions (held-cup visual check, gripper release, return policy)
    # ------------------------------------------------------------------

    async def test_patrol155_held_cup_in_front_of_camera_triggers_deposit(self):
        """Patrol 155 T4: cup lifted into camera close-up (ratio=0, area 4.7x) -> held -> deposit!"""
        inputs = FakeInputs()
        adapter = FakeAdapter()
        picker = FakePickExecutor()
        manager = JubjubManager(adapter, FakeNavigator(), picker, inputs)
        manager.patrol_id = 155
        manager.image_size = (640, 360)

        target = {
            **make_track(25, stamp=10, x=0.26, y=0.0, odom_x=0.26, odom_y=0.0),
            "bbox": [183, 179, 326, 304],
        }

        async def feed_held_frames():
            for sec in (11, 12):
                await asyncio.sleep(0.06)
                manager.update_candidates([{
                    "stamp": {"sec": sec, "nanosec": 0},
                    "frame_id": "depth_cam_color_optical_frame",
                    "bbox": [228, 108, 564, 356],
                    "class_id": 1,
                    "class_name": "plastic",
                    "confidence": 0.78,
                    "depth_sample_ratio": 0.0,
                    "has_depth": False,
                    "depth_m": 0.0,
                }])

        feeder = asyncio.create_task(feed_held_frames())
        await asyncio.wait_for(manager.handle_detection(target), timeout=2.5)
        await feeder

        self.assertEqual(inputs.refine_calls, 1)
        self.assertEqual(picker.deposited, ["plastic"])
        self.assertEqual(picker.gripper_moves, [])
        pick_results = [data for kind, data in adapter.events if kind == "pick_result"]
        self.assertEqual(pick_results[-1]["result"], "collected")

    async def test_held_object_confirmed_by_refine_depth_below_22cm(self):
        """Ambiguous has_depth=False box refined to depth_m=0.16 < 0.22 -> held -> deposit."""
        inputs = FakeInputs()
        inputs.refine_candidate = AsyncMock(return_value={**make_track(25, stamp=11), "depth_m": 0.16})
        adapter = FakeAdapter()
        picker = FakePickExecutor()
        manager = JubjubManager(adapter, FakeNavigator(), picker, inputs)
        manager.patrol_id = 156
        manager.image_size = (640, 360)
        target = {**make_track(25, stamp=10), "bbox": [220, 150, 340, 260]}

        async def feed():
            await asyncio.sleep(0.06)
            candidate = {
                "stamp": {"sec": 11, "nanosec": 0},
                "frame_id": "depth_cam_color_optical_frame",
                "bbox": [230, 155, 350, 265],
                "class_id": 1,
                "class_name": "plastic",
                "confidence": 0.80,
                "depth_sample_ratio": 0.12,
                "has_depth": False,
                "depth_m": 0.0,
            }
            manager.update_candidates([candidate])
            await asyncio.sleep(.1)
            self.assertEqual(picker.deposited, [])
            manager.update_candidates([{**candidate, "stamp": {"sec": 12, "nanosec": 0}}])

        feeder = asyncio.create_task(feed())
        await asyncio.wait_for(manager.handle_detection(target), timeout=2.5)
        await feeder

        self.assertEqual(inputs.refine_candidate.await_count, 2)
        self.assertEqual(picker.deposited, ["plastic"])

    async def test_transparent_floor_object_refined_above_22cm_releases_gripper_and_retries(self):
        """Transparent floor object (has_depth=False, refined 0.38m >= 0.22m) -> present -> open gripper(130) -> retry."""
        inputs = FakeInputs()
        inputs.refine_candidate = AsyncMock(return_value={**make_track(25, stamp=11), "depth_m": 0.38})
        adapter = FakeAdapter()
        picker = FakePickExecutor()
        manager = JubjubManager(adapter, FakeNavigator(), picker, inputs)
        manager.patrol_id = 157
        manager.image_size = (640, 360)
        target = {**make_track(25, stamp=10), "bbox": [220, 150, 340, 260]}

        # Force side retry to return None so we test both visual check and gripper release cleanly.
        manager._side_retry_target = AsyncMock(return_value=None)

        async def feed_floor_frames():
            for sec in (11, 12, 13):
                await asyncio.sleep(0.06)
                manager.update_candidates([{
                    "stamp": {"sec": sec, "nanosec": 0},
                    "frame_id": "depth_cam_color_optical_frame",
                    "bbox": [225, 152, 342, 262],
                    "class_id": 1,
                    "class_name": "plastic",
                    "confidence": 0.75,
                    "depth_sample_ratio": 0.15,
                    "has_depth": False,
                    "depth_m": 0.0,
                }])

        # Shorten visual deadline inside test via monkeypatching time? Wait 3s is fast enough or override method?
        # Here _pick_visual_status runs up to 3.0s for "present" (same as existing design).
        feeder = asyncio.create_task(feed_floor_frames())
        await asyncio.wait_for(manager.handle_detection(target), timeout=4.5)
        await feeder

        self.assertEqual(picker.deposited, [])
        self.assertIn(130, picker.gripper_moves)
        manager._side_retry_target.assert_awaited_once()
        pick_results = [data for kind, data in adapter.events if kind == "pick_result"]
        self.assertEqual(pick_results[-1]["result"], "failed")
        self.assertEqual(pick_results[-1]["reason"], "visual_confirmation_failed")

    async def test_side_collection_bin_never_triggers_held_status(self):
        """Left blue bin (x1=0..225, d=0.20m) must not be mistaken for a held general item."""
        inputs = FakeInputs()
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), inputs)
        manager.image_size = (640, 360)
        target = {
            **make_track(12, stamp=10, material="general"),
            "class_id": 0,
            "class_name": "general",
            "bbox": [140, 200, 230, 290],
        }

        async def feed_bin_and_floor():
            for sec in (11, 12):
                await asyncio.sleep(0.06)
                manager.update_candidates([
                    {
                        "stamp": {"sec": sec, "nanosec": 0},
                        "frame_id": "depth_cam_color_optical_frame",
                        "bbox": [0, 272, 225, 359],  # left blue bin!
                        "class_id": 0,
                        "class_name": "general",
                        "confidence": 0.62,
                        "depth_sample_ratio": 0.74,
                        "has_depth": True,
                        "depth_m": 0.201,
                    },
                ])

        feeder = asyncio.create_task(feed_bin_and_floor())
        status = await asyncio.wait_for(manager._pick_visual_status(target), timeout=2.0)
        await feeder
        # Bin is excluded from both held (outside center band) and present (d < 0.22m), so target is absent.
        self.assertEqual(status, "absent")

    async def test_return_home_allows_collection_only_on_completed(self):
        """Normal completed return allows collection; aborted/stopped return disables it."""
        for end_result, expected_collect in (("completed", True), ("aborted", False), ("stopped", False)):
            with self.subTest(end_result=end_result):
                adapter = FakeAdapter()
                inputs = FakeInputs()
                manager = JubjubManager(adapter, FakeNavigator(), FakePickExecutor(), inputs)
                manager.patrol_id = 158
                manager.home = {"x": 0.0, "y": 0.0}
                if end_result == "stopped":
                    manager.request_stop("patrol_stop")
                seen_flags = []

                async def fake_move(point, *, allow_collection=True, yaw=None, returning=False, tracked=None):
                    seen_flags.append((returning, allow_collection))
                    return NavigationResult.SUCCEEDED, None

                manager._move_until_target = fake_move
                await manager.return_home(end_result)
                self.assertEqual(seen_flags, [(True, expected_collect)])
                self.assertEqual(adapter.events[-1][0], "patrol_end")
                self.assertEqual(adapter.events[-1][1]["result"], end_result)

    async def test_pending_track_cached_and_collected_after_first_target(self):
        """When two stable targets are visible, unselected B is cached and collected after A."""
        inputs = FakeInputs(
            position={"x": 0.0, "y": 0.0, "yaw": 0.0},
            odom_position={"x": 0.0, "y": 0.0, "yaw": 0.0},
        )
        def move_to(x, y, yaw):
            inputs.position = {"x": x, "y": y, "yaw": yaw or 0.0}
            inputs.odom_position = {"x": x, "y": y, "yaw": yaw or 0.0}
        nav = FakeNavigator(on_go_to=move_to)
        picker = FakePickExecutor()
        adapter = FakeAdapter()
        manager = JubjubManager(adapter, nav, picker, inputs)
        manager.patrol_id = 159
        manager.image_size = (640, 360)
        manager.confirm_timeout_s = 1.0
        manager._pick_visual_status = AsyncMock(return_value="absent")

        target_a = make_track(10, stamp=1, x=0.40, y=0.0, odom_x=0.40, odom_y=0.0, material="plastic")
        target_b = make_track(20, stamp=1, x=0.65, y=0.25, odom_x=0.65, odom_y=0.25, material="general")
        manager.update_tracks([target_a, target_b])
        manager.update_tracks([
            {**target_a, "last_seen": {"sec": 2, "nanosec": 0}},
            {**target_b, "last_seen": {"sec": 2, "nanosec": 0}},
        ])

        point = {"seq": 0, "x": 2.0, "y": 0.0}
        selected = manager._select_target(point)
        self.assertEqual(selected["track_id"], 10)
        self.assertIn(20, manager.pending_tracks)

        # Simulate B falling out of live view while picking A, then appearing when robot revisits B.
        manager.update_tracks([])

        async def feed_b_on_revisit():
            while not picker.views:
                await asyncio.sleep(0.01)
            for sec in (5, 6):
                await asyncio.sleep(0.03)
                manager.update_tracks([{**target_b, "last_seen": {"sec": sec, "nanosec": 0}}])

        feeder = asyncio.create_task(feed_b_on_revisit())
        await asyncio.wait_for(manager._collect_pending_targets(point), timeout=3.0)
        await feeder

        self.assertNotIn(20, manager.pending_tracks)
        self.assertEqual(len(nav.goals), 1)
        # Approached B's cached coordinates with a facing yaw!
        self.assertIsNotNone(nav.goals[0][2])
        self.assertEqual(picker.deposited, ["general"])
        self.assertIn(20, manager.handled_tracks)

    async def test_pending_track_missing_on_revisit_marks_handled_without_blind_pick(self):
        """If remembered target B is gone when revisited, never blind-pick and mark handled."""
        inputs = FakeInputs(
            position={"x": 0.0, "y": 0.0, "yaw": 0.0},
            odom_position={"x": 0.0, "y": 0.0, "yaw": 0.0},
        )
        nav = FakeNavigator()
        picker = FakePickExecutor()
        manager = JubjubManager(FakeAdapter(), nav, picker, inputs)
        manager.patrol_id = 160
        manager.image_size = (640, 360)
        manager.confirm_timeout_s = 0.2

        target_b = make_track(21, stamp=2, x=0.60, y=0.10, odom_x=0.60, odom_y=0.10, material="general")
        manager._remember_pending_tracks([target_b])
        manager.update_tracks([])

        await asyncio.wait_for(manager._collect_pending_targets({"seq": 0, "x": 2.0, "y": 0.0}), timeout=2.0)

        self.assertEqual(len(picker.picked), 0)
        self.assertEqual(picker.deposited, [])
        self.assertIn(21, manager.handled_tracks)
        self.assertNotIn(21, manager.pending_tracks)

    async def test_stage3_accepts_conf_046_while_stage1_keeps_050(self):
        """Patrol #162 00:22 regression: Stage 3 accepts conf>=0.40, Stage 1 still requires >=0.50."""
        inputs = FakeInputs()
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), inputs)
        manager.patrol_id = 162
        manager.image_size = (640, 360)
        manager.confirm_timeout_s = 1.0

        # Stage 1 must still reject conf=0.46
        low_far = make_track(15, stamp=1, x=0.50, y=0.0, material="general", confidence=0.46)
        manager.update_tracks([low_far])
        manager.update_tracks([{**low_far, "last_seen": {"sec": 2, "nanosec": 0}}])
        self.assertIsNone(manager._select_target({"seq": 0, "x": 2.0, "y": 0.0}))

        # Stage 3 confirms same track at conf=0.46 and completes pick + deposit
        ref = make_track(15, stamp=2, x=0.26, y=0.0, material="general", confidence=0.58)

        async def feed_low_conf():
            for sec in (3, 4):
                await asyncio.sleep(0.03)
                manager.update_tracks([make_track(15, stamp=sec, x=0.26, y=0.0, material="general", confidence=0.46)])
            while len(manager.pick_executor.picked) < 1:
                await asyncio.sleep(0.01)
            for _ in range(3):
                manager.update_candidates([])
                await asyncio.sleep(0.03)

        feeder = asyncio.create_task(feed_low_conf())
        try:
            confirmed = await asyncio.wait_for(manager._confirm_for_pick(ref, 0), timeout=2.0)
            self.assertIsNotNone(confirmed)
            self.assertAlmostEqual(confirmed["confidence"], 0.46)
            await asyncio.wait_for(manager.handle_detection(confirmed), timeout=2.0)
            self.assertEqual(manager.pick_executor.deposited, ["general"])
        finally:
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)

    def test_min_drive_voltage_lowered_to_9_8v(self):
        """r9: MIN_DRIVE_VOLTAGE lowered from 10.0V to 9.8V so 8m return requires 10.176V."""
        from jubjub_robot.patrol_policy import MIN_DRIVE_VOLTAGE, PatrolPolicy

        self.assertEqual(MIN_DRIVE_VOLTAGE, 9.8)
        self.assertAlmostEqual(PatrolPolicy().required_home_voltage(8.0), 10.176, places=3)

    async def test_stage3_material_flip_keeps_higher_confidence_material(self):
        """Patrol #162 00:38 regression: material flip keeps whichever sighting has higher confidence."""
        inputs = FakeInputs()
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), inputs)
        manager.patrol_id = 162
        manager.confirm_timeout_s = 1.0

        # Case 1: far plastic(0.76) -> near general(0.50) => keep plastic
        ref_plastic = make_track(19, stamp=2, x=0.24, y=0.0, material="plastic", confidence=0.76)

        async def feed_glare_general():
            for sec in (3, 4):
                await asyncio.sleep(0.03)
                manager.update_tracks([make_track(20, stamp=sec, x=0.24, y=0.02, material="general", confidence=0.50)])

        feeder = asyncio.create_task(feed_glare_general())
        confirmed = await asyncio.wait_for(manager._confirm_for_pick(ref_plastic, 0), timeout=2.0)
        await feeder
        self.assertIsNotNone(confirmed)
        self.assertEqual(confirmed["material"], "plastic")

        # Case 2: far general(0.52) -> near can(0.88) => update to can
        ref_general = make_track(30, stamp=5, x=0.24, y=0.0, material="general", confidence=0.52)

        async def feed_clear_can():
            for sec in (6, 7):
                await asyncio.sleep(0.03)
                manager.update_tracks([make_track(30, stamp=sec, x=0.24, y=0.0, material="can", confidence=0.88)])

        feeder = asyncio.create_task(feed_clear_can())
        confirmed2 = await asyncio.wait_for(manager._confirm_for_pick(ref_general, 0), timeout=2.0)
        await feeder
        self.assertIsNotNone(confirmed2)
        self.assertEqual(confirmed2["material"], "can")
        self.assertTrue(confirmed2["material_changed"])

    def test_stage2_stage3_caches_visible_neighbor_tracks_like_id8(self):
        """Patrol #295 0:21/0:31 regression: neighbor ID 8 seen alongside active track 4 is cached."""
        inputs = FakeInputs()
        manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), inputs)
        manager.image_size = (640, 360)
        active_t4 = make_track(4, stamp=2, x=0.25, y=0.0, material="general", confidence=0.93)
        dup_t5 = make_track(5, stamp=2, x=0.26, y=0.02, material="general", confidence=0.80)
        neighbor_t8 = make_track(8, stamp=2, x=0.30, y=-0.26, material="plastic", confidence=0.82)

        for stamp in (1, 2):
            t4 = make_track(4, stamp=stamp, x=0.25, y=0.0, material="general", confidence=0.93)
            t5 = make_track(5, stamp=stamp, x=0.26, y=0.02, material="general", confidence=0.80)
            t8 = make_track(8, stamp=stamp, x=0.30, y=-0.26, material="plastic", confidence=0.82)
            manager.update_tracks([t4, t5, t8])

        manager._cache_visible_neighbors(active_t4)
        self.assertIn(8, manager.pending_tracks)
        self.assertNotIn(4, manager.pending_tracks)
        self.assertNotIn(5, manager.pending_tracks)  # within 15 cm of active_t4 -> duplicate ignored


if __name__ == "__main__":
    unittest.main()
