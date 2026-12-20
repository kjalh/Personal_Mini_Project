"""Only local ROS doubles. No robot or actuator calls."""
import asyncio
import math
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import test_bin_clearance
from jubjub_robot import bin_sorter as b


class Drop674(unittest.IsolatedAsyncioTestCase):
    def test_674_approach_margin(self):
        raw=(.3455721065,-.0396306255,.22)
        dx,dy=b.box_step({0:raw})
        self.assertTrue(.08 <= math.hypot(dx,dy) <= .20)
        self.assertAlmostEqual(raw[0]-dx,.271)
        self.assertAlmostEqual(dy,raw[1])
        # Hypothetical repeat of the previous 18.3 mm longitudinal residual.
        self.assertGreater(raw[0]-dx-.0183,b.BOX_MIN_X)
        self.assertTrue(b.box_recheck_needed((.2487,.0646,.22)))
        self.assertFalse(b.box_recheck_needed((.2487,.0646,.15)))

    def test_tilt_and_no_peer(self):
        p=(.251,.049,.22)
        pair={0:p,3:(.301,-.201,.22)}
        axis=b.confirmed_box_axis([pair]*3,0,p)
        choices=list(b.box_drop_candidates(p,axis))
        self.assertGreater(choices[1][0][0],p[0])
        self.assertGreater(choices[1][0][1],p[1])
        self.assertIsNone(b.confirmed_box_axis([pair]*2,0,p))
        self.assertIsNone(b.confirmed_box_axis([pair]*2+[{0:p,3:(.241,-.21,.22)}],0,p))
        for pt,_ in b.box_drop_candidates(p,None):
            self.assertEqual(pt[:2],p[:2])
        for candidate,_ in choices:
            self.assertLessEqual(math.hypot(*candidate[:2]),.285)
        self.assertEqual(len(list(b.box_drop_candidates((.22,.1,.15),axis))),1)

    def fixture(self,side="left"):
        fixture=test_bin_clearance.BinClearance()
        fixture.setUp()
        s=fixture.sorter
        mid=b.MARKER_FOR_SIDE[side]
        raw=(.253,.04 if side=="left" else -.04,.22)
        s.drop_points_base={mid:raw}
        s._box_axes={mid:(raw,(1.,0.))}
        return fixture,s

    async def test_original_success_no_extra_calls(self):
        for side in ("left","right"):
            f,s=self.fixture(side)
            self.assertIsNotNone(await s._plan_drop(side))
            self.assertEqual(f.ik_calls,3)
            s._move_steps.assert_not_awaited()

    async def test_retry_only_final_stage_before_motion(self):
        f,s=self.fixture()
        orig=s._ik_client.call_async
        def ik(req):
            if f.ik_calls==2:
                f.ik_calls+=1
                fut=asyncio.get_running_loop().create_future()
                fut.set_result(NS(success=True,pulse=[]))
                return fut
            return orig(req)
        s._ik_client.call_async=ik
        goal=await s._plan_drop("left")
        self.assertIsNotNone(goal)
        self.assertEqual(f.ik_calls,4)
        self.assertEqual(s.drop_points_base[0][0],.253)
        self.assertAlmostEqual(b.clearance_tip(goal,s.fk_offset)[0],.265,delta=.006)
        s._move_steps.assert_not_awaited()

    async def test_service_or_fk_failure_no_retry(self):
        f,s=self.fixture()
        f.fail_ik=3
        self.assertIsNone(await s._plan_drop("left"))
        self.assertEqual(f.ik_calls,3)
        self.assertFalse(s._drop_paths)
        f,s=self.fixture()
        f.bad_fk=True
        self.assertIsNone(await s._plan_drop("left"))
        self.assertEqual(f.ik_calls,0)

    def setup_scan(self, measured):
        s=b.BinSorter(None)
        s.record("plastic")
        s.node=NS(local_odom_ready=lambda:True,odom_position=dict(x=0.,y=0.,yaw=0.),
                  manager=NS(navigator=NS(drop_reverse_clear=Mock(return_value=False))))
        s._move_steps=AsyncMock(return_value=True)
        s._plan_drop=AsyncMock(return_value=None)
        seq=iter(measured)
        async def rescan(sides):
            raw=(next(seq),.0646,.22)
            s.last_marker_checks[0]=(7,raw,None)
            return {0:raw}
        s.scan_for_sides=AsyncMock(side_effect=rescan)
        return s

    async def test_674_persistently_close_no_blind_motion(self):
        s=self.setup_scan([.2487,.2487])
        move=AsyncMock()
        self.assertEqual(await s.empty_with_approach(move),(False,"left:drop_too_close"))
        self.assertEqual(s.scan_for_sides.await_count,2)
        s._plan_drop.assert_not_awaited()
        move.assert_not_awaited()
        self.assertEqual(s.bins["left"],["plastic"])

    async def test_674_rescan_can_plan_but_never_claim_success(self):
        s=self.setup_scan([.2487,.254])
        move=AsyncMock()
        self.assertEqual(await s.empty_with_approach(move),(False,"left:drop_pose_unconfirmed"))
        move.assert_not_awaited()
        s._plan_drop.assert_awaited_once_with("left")
        self.assertEqual(s.bins["left"],["plastic"])

    async def test_two_sides_independent(self):
        s=self.setup_scan([])
        s.record("general")
        s.scan_for_sides=AsyncMock(return_value={0:(.2487,.065,.22),3:(.26,-.10,.22)})
        self.assertEqual(await s.empty_at_home(),(False,"left:drop_too_close,right:drop_pose_unconfirmed"))
        s._plan_drop.assert_awaited_once_with("right")
        self.assertTrue(all(s.bins.values()))

    async def test_boundary_fresh_consensus(self):
        import sys
        from unittest.mock import patch
        for values, expected in [([.2487]*3+[.254]*4,True),([.2487]*7,False),([.2487]*3+[.254]*3,False)]:
            s=b.BinSorter(None)
            s._ensure_camera=Mock()
            s._cam_info=NS(header=NS(frame_id="cam"),width=1,height=1,k=[1]*9,d=[])
            s._rgb_msg=None
            clock=NS(t=0.,i=0)
            async def tick(dt):
                clock.t+=dt
                if clock.i<len(values):
                    clock.i+=1
                    s._rgb_msg=NS(header=NS(frame_id="cam",stamp=NS(sec=1,nanosec=clock.i)),width=1,height=1)
            s.node=NS(get_clock=lambda:NS(now=lambda:NS(nanoseconds=10**9)),
                      tf_buffer=NS(lookup_transform=lambda *_:NS(transform=NS(rotation=NS(x=0,y=0,z=0,w=1)))))
            bridge=NS(CvBridge=lambda:NS(imgmsg_to_cv2=lambda *a,**k:None))
            with (patch.dict(sys.modules,{"cv_bridge":bridge}),
                  patch("rclpy.time.Time.from_msg",side_effect=lambda t:t,create=True),
                  patch("tf2_geometry_msgs.do_transform_point",side_effect=lambda pt,tf:pt),
                  patch.object(b,"time",NS(monotonic=lambda:clock.t)),
                  patch.object(b.asyncio,"sleep",new=tick),
                  patch.object(b,"camera_floor_normal",return_value=(0,0,1)),
                  patch.object(b,"detect_markers_drop_points_cam",side_effect=[{0:(x,.0646,.22)} for x in values])):
                result=await s.scan_markers(timeout_s=2.,target_ids={0})
            self.assertEqual(s._scan_counts[0],len(values))
            self.assertEqual(0 in result and result[0][0]>=.25,expected)
