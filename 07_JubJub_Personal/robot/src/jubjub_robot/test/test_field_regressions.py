"""Regression probes using recorded failure conditions, synthetic depth and stubbed transport."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace as NS

import cv2
import numpy as np

from jubjub_robot.bin_sorter import BinSorter, stable_drop_point
from jubjub_robot.grasp_surface import choose_grasp
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult
from test_v2_collection_pipeline import FakeAdapter, FakeInputs, FakeNavigator, FakePickExecutor, make_track
import test_field_patrol as fixtures


class FieldRegression(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.picker, self.inputs, self.adapter = FakePickExecutor(), FakeInputs(), FakeAdapter()
        self.sorter = BinSorter(node=None)
        self.m = JubjubManager(self.adapter, FakeNavigator(), self.picker, self.inputs, bin_sorter=self.sorter)
        self.m.patrol_id = 55
        self.m.image_size = (640, 360)
        self.target = make_track()

    def test_uniform_body_prefers_central_grip(self):
        depth = np.full((360,640), .5, np.float32)
        depth[60:300,275:365] = .48
        result, reason = choose_grasp(depth, depth>0, [270,55,370,305], [600,0,320,0,600,180,0,0,1])
        self.assertIsNotNone(result,reason)
        self.assertLess(np.linalg.norm(result[0][:2]),.010)

    def test_two_marker_clusters_are_ambiguous(self):
        self.assertIsNone(stable_drop_point([(.22,.06,.14)]*3 + [(.24,-.10,.14)]*3))

    async def test_failed_alternating_corridor_legs_do_not_loop(self):
        f = fixtures.BlockedCorridor()
        f.setUp()
        for x in [1.20,1.6,1.20,1.6]:
            self.assertEqual(await f.nav._patrol_leg(x,.35),NavigationResult.FAILED)
        self.assertEqual(f.nav._send.await_count,2)

    async def test_missing_geometry_cannot_override_rejected_width(self):
        from jubjub_robot.robot_inputs import RobotInputs
        response=NS(success=True,grasp_valid=False,reason="grasp_width_out_of_range min=0.118 max=0.143 allowed=0.04-0.10; grasp_rgb_width_out_of_range width=0.149 allowed=0.025-0.105")
        future=asyncio.get_running_loop().create_future()
        future.set_result(response)
        self.inputs.candidate_for_track=lambda _:dict(frame_id="camera",stamp=dict(sec=1,nanosec=0),bbox=[95,85,270,260])
        self.inputs.get_logger=Mock()
        self.inputs.refine_client=NS(service_is_ready=lambda:True,call_async=lambda _:future)
        self.inputs.grasp_point=lambda t:RobotInputs.grasp_point(self.inputs,t)
        self.m._pick_visual_status=AsyncMock(return_value="absent")
        await self.m.handle_detection(self.target)
        self.assertFalse(self.picker.picked)
        self.assertFalse(self.sorter.has_items())

    async def test_one_frame_repeated_cannot_prove_absence(self):
        from jubjub_robot.robot_inputs import RobotInputs
        self.inputs.get_clock=lambda:NS(now=lambda:NS(nanoseconds=100))
        self.inputs.observation_after_ns=100
        self.inputs.candidate_frames=[]
        self.inputs.manager=self.m
        self.inputs.stamp_data=RobotInputs.stamp_data
        self.inputs.is_fresh=lambda _:True
        msg=NS(header=NS(stamp=NS(sec=0,nanosec=105),frame_id="camera"),detections=[])
        async def feed(_):
            RobotInputs.on_detections(self.inputs,msg)
            clock.monotonic.return_value+=.6
        with patch("jubjub_robot.jubjub_manager.time") as clock, patch("jubjub_robot.jubjub_manager.asyncio.sleep",new=feed):
            clock.monotonic.return_value=0.
            self.assertEqual(await self.m._pick_visual_status(self.target),"unknown")

    async def test_missing_feedback_during_carry_cannot_register_empty_bin(self):
        self.m._pick_visual_status=AsyncMock(return_value="held")
        self.picker.deposit=AsyncMock(return_value=(False,"deposit_grip_lost"))
        await self.m.handle_detection(self.target)
        self.assertFalse(self.sorter.has_items())
        self.assertTrue(self.m.unconfirmed_deposits)

    async def test_unverified_load_prevents_new_pick_into_same_basket(self):
        self.m._pick_visual_status=AsyncMock(return_value="held")
        self.picker.deposit=AsyncMock(return_value=(False,"deposit_grip_lost"))
        await self.m.handle_detection(self.target)
        await self.m.handle_detection(make_track(4,stamp=4,material="can"))
        self.assertEqual(len(self.picker.picked),1)

    def test_thin_load_requires_separate_carry_frames_and_release(self):
        self.target.update(material="plastic", bbox=[260,168,380,275])
        self.picker.carry_start_ns=10**9
        self.picker.thin_transfer=True
        def frame(ns):
            return [dict(stamp=dict(sec=ns//10**9,nanosec=ns%10**9),
                         class_id=self.target["class_id"],confidence=.9,
                         bbox=[185,110,500,358],has_depth=False)]
        self.picker.carry_images=[frame(ns) for ns in (1100000000,1800000000,2900000000)]
        self.assertTrue(self.m._thin_carried(self.target,"held"))
        self.assertFalse(self.m._thin_carried(self.target,"absent"))
        self.picker.thin_transfer=False
        self.assertFalse(self.m._thin_carried(self.target,"held"))
        self.picker.thin_transfer=True
        self.picker.carry_images=[frame(2900000000)]*4
        self.assertFalse(self.m._thin_carried(self.target,"held"))

    def test_static_or_globally_changed_frame_does_not_prove_a_release(self):
        from jubjub_robot.pick_executor import _release_change
        bg=np.zeros((90,160),np.uint8)
        def jpg(frame):
            return cv2.imencode(".jpg",frame)[1].tobytes()
        for img in (bg, bg+255):
            self.assertFalse(_release_change([(900000000,jpg(bg)),(1700000000,jpg(img)),
                                             (2100000000,jpg(img))],1000000000))

    async def test_floor_drop_does_not_contaminate_bin_inventory(self):
        self.m._pick_visual_status=AsyncMock(return_value="absent")
        self.picker.deposit=AsyncMock(return_value=(False,"deposit_grip_lost"))
        self.m._returned_to_floor=AsyncMock(return_value=321)
        await self.m.handle_detection(self.target)
        self.assertTrue(self.m._is_in_cooldown(321))
        self.assertTrue(self.sorter.can_store(self.target["material"]))
        self.assertFalse(self.sorter.has_items())
        self.assertFalse(self.m.unconfirmed_deposits)

    def test_one_glare_line_cannot_supply_a_cup_width(self):
        depth = np.full((360,640), .5, np.float32)
        rgb = np.full((360,640,3),115,np.uint8)
        cv2.line(rgb,(300,110),(300,245),(250,250,250),3)
        result, reason = choose_grasp(depth,depth>0,[270,90,370,270],[600,0,320,0,600,180,0,0,1],rgb)
        self.assertIsNone(result, reason)

    def test_overwide_surface_with_partial_ir_is_not_a_narrow_target(self):
        depth = np.full((360,640), .5, np.float32)
        depth[55:305,220:420] = .48
        valid = np.zeros_like(depth, dtype=bool)
        valid[:,240:340] = True
        result, reason = choose_grasp(depth,valid,[215,50,425,310],[600,0,320,0,600,180,0,0,1])
        self.assertIsNone(result, reason)

    def test_misaligned_or_unreachable_marker_cannot_be_clamped_to_another_zone(self):
        for p in ((.58,.10,.14),(.21,.06,.42),(.21,.06,-.15)):
            with self.subTest(p=p):
                self.assertIsNone(stable_drop_point([p]*4))

    def test_global_brightness_cannot_prove_bin_empty(self):
        from jubjub_robot.bin_sorter import bin_change_visible
        before = np.full((120,160,3),110,np.uint8)
        cv2.rectangle(before,(50,30),(85,90),(175,175,175),-1)
        self.assertFalse(bin_change_visible(before,before+35))

    async def test_fresh_geometry_can_rescue_a_single_rejection(self):
        self.inputs.last_grasp_failure = "grasp_frame_missing"
        valid = ({"x":.249,"y":.00,"z":.034},.2,.058)
        self.inputs.grasp_point = AsyncMock(side_effect=[None,valid])
        self.m._observe_target = AsyncMock(return_value=make_track(3,stamp=3))
        self.m._pick_visual_status = AsyncMock(return_value="held")
        await self.m.handle_detection(self.target)
        self.assertEqual(self.inputs.grasp_point.await_count, 2)
        self.assertEqual([t["track_id"] for t in self.picker.picked],[3])
        self.assertEqual(self.sorter.bins["left"],["plastic"])

    async def test_unverified_left_does_not_block_verified_right(self):
        self.sorter.record("plastic")
        self.sorter.mark_unverified("can")
        self.sorter.record("glass")
        self.sorter.scan_for_sides = AsyncMock(return_value={})
        self.sorter._move_steps = AsyncMock(return_value=True)
        ok, reason = await self.sorter.empty_at_home()
        self.assertFalse(ok)
        self.assertIn("left:inventory_unverified",reason)
        self.sorter.scan_for_sides.assert_awaited_once_with(["right"])
        self.assertEqual(self.sorter.bins,{"left":["plastic"], "right":["glass"]})
        self.assertFalse(self.sorter.can_store("plastic"))
        self.assertTrue(self.sorter.can_store("glass"))

    async def test_full_bin_cannot_accept_another_item(self):
        from jubjub_robot.bin_sorter import MAX_ITEMS_PER_BIN
        for _ in range(MAX_ITEMS_PER_BIN):
            self.sorter.record("can")
        await self.m.handle_detection(self.target)
        self.assertFalse(self.picker.picked)
        self.assertTrue(self.sorter.can_store("glass"))

    async def test_adjusted_route_failure_and_ordinary_leg_share_one_limit(self):
        f=fixtures.BlockedCorridor()
        f.setUp()
        await f.nav._patrol_leg(1.2,.35,adjusted=True)
        await f.nav._patrol_leg(1.2,.35)
        self.assertEqual(f.nav._send.await_count,1)
        self.assertEqual(len(f.nav._send.await_args.args[1].poses),1)

    def test_same_id_at_two_positions_is_ambiguous(self):
        from test_bin_sorter import render_synthetic_marker_image
        from jubjub_robot.bin_sorter import detect_markers_drop_points_cam
        k=np.array([[560.,0,320.],[0,560.,180.],[0.,0,1.]])
        rot = np.array([np.deg2rad(137.),0.,0.])
        img = render_synthetic_marker_image([(3,rot,np.array([x,.02,.45])) for x in (-.11,.11)],k)
        self.assertNotIn(3,detect_markers_drop_points_cam(img,k,np.zeros(5)))

    def test_recorded_305_clamp_would_move_drop_by_nine_cm(self):
        samples=[(.3698,-.077,.1563),(.3674,-.0778,.1544),(.394,-.0861,.1298),(.3705,-.0785,.1522)]
        self.assertIsNone(stable_drop_point(samples))
        self.assertIsNone(stable_drop_point([(.299,-.03,.15)]*3))  # Also needs base approach.
        self.assertIsNotNone(stable_drop_point([(.27,-.03,.15)]*3))

    def test_displaced_white_item_does_not_prove_removal(self):
        from jubjub_robot.bin_sorter import bin_change_visible
        before = np.full((240,320,3),100,np.uint8)
        cv2.rectangle(before,(70,65),(140,165),(225,225,225),-1)
        self.assertFalse(bin_change_visible(before,np.roll(before,90,axis=1)))
        self.assertTrue(bin_change_visible(before,np.full_like(before,100)))

    async def test_same_floor_object_reclassified_does_not_mean_absent(self):
        def tick():
            return dict(class_id=2,class_name="can",confidence=.85,has_depth=True,depth_m=.26,
                        bbox=self.target["bbox"],stamp=dict(sec=5,nanosec=int(clock.monotonic.return_value*10)))
        async def feed(_):
            self.m.update_candidates([tick()])
            clock.monotonic.return_value+=.55
        with patch("jubjub_robot.jubjub_manager.time") as clock, patch("jubjub_robot.jubjub_manager.asyncio.sleep",new=feed):
            clock.monotonic.return_value=0.
            self.assertEqual(await self.m._pick_visual_status(self.target),"unknown")

    async def test_deposit_plan_failure_does_not_resume_driving_with_load(self):
        self.m._pick_visual_status=AsyncMock(return_value="held")
        self.picker.deposit=AsyncMock(return_value=(False,"deposit_unreachable"))
        with self.assertRaisesRegex(RuntimeError,"deposit_unreachable"):
            await self.m.handle_detection(self.target)
        self.assertTrue(self.m.stop_requested)

    def test_two_unconnected_lines_do_not_bound_a_cup(self):
        depth = np.full((360,640), .5, np.float32)
        rgb = np.full((360,640,3),115,np.uint8)
        for x in (292,348):
            cv2.line(rgb,(x,80),(x,280),(250,250,250),4)
        result, reason = choose_grasp(depth,depth>0,[280,68,360,292],[600,0,320,0,600,180,0,0,1],rgb)
        self.assertIsNone(result,reason)

    def test_do_not_pick_far_end_of_forked_shape(self):
        depth = np.full((360,640),.5,np.float32)
        depth[120:240,212:428]=.477
        depth[158:202,230:428]=.5
        result, reason = choose_grasp(depth,depth>0,[207,115,433,245],[600,0,320,0,600,180,0,0,1])
        self.assertIsNone(result,reason)

    def test_approach_after_map_shift_uses_local_bearing(self):
        import math
        self.inputs.position=dict(x=1.,y=2.,yaw=math.pi/2)
        self.inputs.odom_position=dict(x=.1,y=.1,yaw=0.)
        target=make_track(x=.6,y=.1,odom_x=.6,odom_y=.1)
        goal=self.m._approach_point(2,self.inputs.position,target)
        self.assertAlmostEqual(goal["x"],1.)
        self.assertAlmostEqual(goal["y"],2.28)

    def test_previous_odom_is_invalid_if_current_transform_stale(self):
        from jubjub_robot.robot_inputs import RobotInputs
        rotation=NS(x=0.,y=0.,z=0.,w=1.)
        tf=NS(rotation=rotation,translation=NS(x=1.,y=2.))
        self.inputs.tf_buffer=NS(lookup_transform=lambda dest,*_:NS(header=NS(stamp=NS(sec=1 if dest=="map" else 0,nanosec=0)),transform=tf))
        self.inputs.is_fresh=lambda stamp: stamp.sec==1
        RobotInputs.refresh_pose(self.inputs)
        self.assertEqual(self.inputs.position["x"],1.)
        self.assertIsNone(self.inputs.odom_position)

    async def test_home_alignment_never_drives_back_to_blocked_original_goal(self):
        self.m.navigator.approach_allowed=lambda x,y:False
        self.m.navigator.go_to=AsyncMock(return_value=NavigationResult.SUCCEEDED)
        with self.assertRaisesRegex(RuntimeError,"home_alignment_blocked"):
            await self.m._align_for_sort(dict(seq=-1,x=1.,y=2.))
        self.m.navigator.go_to.assert_not_awaited()

    async def test_new_obstacle_before_approach_stops_goal_dispatch(self):
        self.m.navigator.approach_allowed=lambda x,y:False
        self.m._move_once=AsyncMock(return_value=(NavigationResult.SUCCEEDED,None))
        result,_=await self.m._move_until_target(dict(seq=3,x=1.,y=1.),allow_collection=False,tracked=self.target)
        self.assertEqual(result,NavigationResult.FAILED)
        self.m._move_once.assert_not_awaited()

    async def test_reclassification_between_attempts_never_changes_bin(self):
        self.m._pick_visual_status=AsyncMock(side_effect=["present","held"])
        self.m._side_retry_target=AsyncMock(return_value=make_track(5,stamp=12,material="general"))
        await self.m.handle_detection(self.target)
        self.assertEqual(len(self.picker.picked),1)
        self.assertEqual(self.picker.deposited,[])
        self.assertFalse(self.sorter.has_items())

    async def test_failed_drop_ik_stays_out_of_loaded_basket(self):
        self.sorter.record("general")
        self.sorter._move_steps=AsyncMock(return_value=True)
        self.sorter._ik_client=NS(service_is_ready=lambda:False)
        self.sorter._ensure_ros_io=Mock()
        self.sorter._calibrate_fk_offset=AsyncMock()
        self.sorter.scan_markers=AsyncMock(return_value={3:(.24,-.05,.14)})
        self.sorter._fresh_hover_frame=AsyncMock(return_value=None)
        ok,reason=await self.sorter.empty_at_home()
        self.assertFalse(ok)
        self.assertIn("drop_pose_unconfirmed",reason)
        self.sorter._fresh_hover_frame.assert_not_awaited()
        self.assertEqual(self.sorter.bins["right"],["general"])

    async def test_failed_scan_calibration_cannot_use_zero_offset(self):
        self.sorter.record("general")
        self.sorter._move_steps = AsyncMock(return_value=True)
        self.sorter._calibrate_fk_offset = AsyncMock(return_value=False)
        self.sorter.scan_markers = AsyncMock(return_value={})
        result = await self.sorter.empty_at_home()
        self.assertEqual(result, (False,"drop_calibration_unconfirmed"))
        self.sorter.scan_markers.assert_not_awaited()

    async def test_markers_at_same_drop_center_cannot_sort_two_bins(self):
        self.sorter._move_steps=AsyncMock(return_value=True)
        self.sorter._calibrate_fk_offset=AsyncMock(return_value=True)
        self.sorter.scan_markers=AsyncMock(side_effect=[{0:(.24,.00,.14)},{3:(.24,.01,.14)}])
        with self.assertRaisesRegex(RuntimeError,"drop_zones_overlap"):
            await self.sorter.scan_for_sides(["left","right"])
        self.assertFalse(self.sorter.drop_points_base)

    async def test_measured_point_over_reach_is_not_sent_to_the_arm(self):
        self.target.update(x=.278,odom_x=.278)
        self.inputs.grasp_point=AsyncMock(return_value=({"x":.303,"y":.029,"z":.041},.1,.041))
        self.m._pick_visual_status=AsyncMock(return_value="absent")
        await self.m.handle_detection(self.target)
        self.assertFalse(self.picker.picked)
        self.assertFalse(self.sorter.has_items())

    async def test_new_capture_cannot_use_clipped_bounds_for_measured_pick(self):
        self.target["bbox"] = [0, 51, 30, 88]
        self.m._pick_visual_status=AsyncMock(return_value="absent")
        await self.m.handle_detection(self.target)
        self.assertFalse(self.picker.picked)

    def test_oblique_marker_cannot_reverse_floor_normal(self):
        from test_bin_sorter import render_synthetic_marker_image
        from jubjub_robot.bin_sorter import detect_markers_drop_points_cam
        k=np.array([[358.47568,0,318.16577],[0,358.47568,180.17999],[0,0,1.]])
        rot=cv2.Rodrigues(np.array([np.deg2rad(137.),0.,0.]))[0] @ cv2.Rodrigues(np.array([0.,0.,np.deg2rad(25.)]))[0]
        xyz=np.array([0.,.025,.55])
        image=render_synthetic_marker_image([(3,cv2.Rodrigues(rot)[0],xyz)],k)
        jpeg=cv2.imdecode(cv2.imencode(".jpg",image,[int(cv2.IMWRITE_JPEG_QUALITY),83])[1],1)
        pts=detect_markers_drop_points_cam(jpeg,k,np.zeros(5),target_ids=[3],floor_normal_cam=rot[:,2])
        self.assertEqual(detect_markers_drop_points_cam(
            jpeg,k,np.zeros(5),target_ids=[3],floor_normal_cam=-rot[:,2]),{})
        if 3 in pts:
            expected=xyz+rot@np.array([0.,-.11,.13])
            self.assertLess(np.linalg.norm(np.array(pts[3])-expected),.035)

    def test_floor_normal_from_camera_to_base_quaternion(self):
        from jubjub_robot.bin_sorter import camera_floor_normal
        pitch = np.deg2rad(137.)
        qx,qw = np.sin(-pitch/2),np.cos(-pitch/2)
        np.testing.assert_allclose(camera_floor_normal(qx,0.,0.,qw),
                                   [0.,-np.sin(pitch),np.cos(pitch)],atol=1e-6)
        self.assertIsNone(camera_floor_normal(0.,0.,0.,0.))

    def test_marker_report_distinguishes_coverage_and_reach(self):
        from jubjub_robot.bin_sorter import marker_guidance
        self.assertIn("모서리",marker_guidance(0,0,None,"samples"))
        self.assertIn("8.6cm",marker_guidance(3,4,(.3629,-.0758,.1625),"reach"))
        self.assertIn("보류",marker_guidance(3,4,(.3629,-.0758,.1625),"reach"))
        self.assertIn("통과",marker_guidance(3,3,(.24,-.03,.13),None))

    async def test_passive_scan_opens_no_arm_interfaces(self):
        import sys
        self.sorter.node = NS(get_clock=lambda:NS(now=lambda:NS(nanoseconds=10)))
        self.sorter._ensure_camera = Mock()
        self.sorter._ensure_ros_io = Mock(side_effect=AssertionError("actuator interface"))
        with patch.dict(sys.modules, {"cv_bridge":NS(CvBridge=Mock())}):
            self.assertEqual(await self.sorter.scan_markers(timeout_s=0.), {})
        self.sorter._ensure_camera.assert_called_once()
        self.sorter._ensure_ros_io.assert_not_called()
