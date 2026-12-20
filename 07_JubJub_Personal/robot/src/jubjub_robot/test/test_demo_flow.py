"""Offline checks for the final demonstration. No physical commands."""
import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import cv2
import numpy as np

from jubjub_robot.bin_sorter import BinSorter, marker_assessment, bin_structure_match
from jubjub_robot.pick_executor import _release_change
from jubjub_robot.jubjub_manager import RobotState
from jubjub_robot.robot_types import NavigationResult
import test_navigation_geometry as nav_fixture
import test_grip_retry_side as grip_fixture
import test_field_patrol as field


class DemoFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        f = field.FieldPatrol()
        f.setUp()
        self.f, self.m, self.sorter = f, f.m, f.sorter
        f.inputs.wait_stopped = AsyncMock(return_value=True)

    def test_early_scan_only_for_tight_consensus_no_shortcut_to_release(self):
        from jubjub_robot.bin_sorter import scan_consensus
        p = (.383, -.003, .169)
        self.assertFalse(scan_consensus([p]*5))
        self.assertTrue(scan_consensus([p]*6))
        self.assertEqual(marker_assessment([p]*6)[1:], (None, 'reach'))
        self.assertFalse(scan_consensus([p]*3+[(.414,-.003,.169)]*3))
        self.assertFalse(scan_consensus([(.383,0.,.185)]*10))
        self.assertTrue(scan_consensus([(.2,0.,.14)]*3))

    async def test_loaded_home_leg_collects_live_and_cached_targets(self):
        self.sorter.record("general")
        self.sorter.record("plastic")
        self.m.waypoint_collection = False
        self.m._move_until_target.side_effect = [
            (NavigationResult.CANCELED, self.f.target), (NavigationResult.SUCCEEDED, None)]
        self.m._approach_and_pick = AsyncMock()
        self.m._select_target = Mock(return_value=None)
        self.m._pop_pending_target = Mock(side_effect=[self.f.target, None])
        self.m._approach_cached_and_pick = AsyncMock()
        self.sorter.empty_with_approach = AsyncMock(return_value=(True,None))
        await self.m.return_home("completed")
        self.assertEqual([call.kwargs["allow_collection"] for call in
                          self.m._move_until_target.await_args_list], [True,True])
        self.m._approach_and_pick.assert_awaited_once()
        self.m._approach_cached_and_pick.assert_awaited_once()

    def test_646_forward_goal_stays_centered(self):
        from jubjub_robot.bin_sorter import drop_approach_offset
        for x in (.30911578, .31479445):
            dx, dy = drop_approach_offset({0:(x,.00065,.1722)})
            self.assertTrue(.23 <= x-dx <= .25, (x,dx,dy))
            self.assertEqual(dy,0.)

    async def test_646_overshoot_rescans_once_before_planning(self):
        sorter = self.sorter
        sorter.record("plastic")
        pose = dict(x=0.,y=0.,yaw=0.)
        sorter.node = NS(odom_position=pose,local_odom_ready=lambda:True)
        sorter._move_steps = AsyncMock(return_value=True)
        sorter._plan_drop = AsyncMock(return_value=None)
        async def scan(sides):
            raw = (.1712-pose["x"],-.1123,.148)
            sorter.last_marker_checks[0] = (3,raw,None)
            return {0:raw}
        sorter.scan_for_sides = AsyncMock(side_effect=scan)
        async def reverse(dx,dy):
            self.assertAlmostEqual(dx,-.0688)
            self.assertEqual(dy,0.)
            sorter._plan_drop.assert_not_awaited()
            pose["x"] += dx
            return True
        move = AsyncMock(side_effect=reverse)
        self.assertEqual(await sorter.empty_with_approach(move),(False,"left:drop_pose_unconfirmed"))
        self.assertEqual(sorter.scan_for_sides.await_count,2)
        move.assert_awaited_once()
        sorter._plan_drop.assert_awaited_once()
        self.assertEqual(sorter.bins["left"],["plastic"])
        pose["x"]=0.
        sorter.node.manager = NS(navigator=NS(drop_reverse_clear=Mock(return_value=False)))
        self.assertEqual(await sorter.empty_with_approach(move),(False,"left:drop_too_close"))
        move.assert_awaited_once()
        self.assertEqual(self.m._sort_report((1,0),True,"left:drop_too_close")[0],"sort_partial")
        self.assertEqual(self.m._sort_report((1,0),True,"left:drop_clearance")[0],"sort_partial")

    async def test_646_reverse_clearance_pause_and_progress(self):
        self.f._drop_setup331()
        nav = self.f.nav
        nav.drop_reverse_clear = Mock(return_value=False)
        nav.back_up_for_drop = AsyncMock()
        self.assertFalse(await self.m._approach_drop(-.0688,0.))
        nav.drop_reverse_clear.return_value = True
        self.assertFalse(await self.m._approach_drop(-.11,0.))
        self.assertFalse(await self.m._approach_drop(-.07,.01))
        self.m.user_pause_event.set()
        self.assertFalse(await self.m._approach_drop(-.0688,0.))
        self.m.user_pause_event.clear()
        nav.back_up_for_drop.assert_not_awaited()
        async def reverse(distance):
            self.f.inputs.odom_position = dict(x=-distance,y=0.,yaw=0.)
            return NavigationResult.SUCCEEDED
        nav.back_up_for_drop.side_effect = reverse
        self.assertTrue(await self.m._approach_drop(-.0688,0.))
        nav.back_up_for_drop.assert_awaited_once()
        self.assertFalse(nav.goals)

    async def test_646_nav2_backup_uses_owned_goal(self):
        from jubjub_robot.navigator import Navigator
        nav = Navigator.__new__(Navigator)
        nav.node = self.f.inputs
        nav._busy = nav._faulted = False
        nav._idle = asyncio.Event()
        nav.backup = Mock()
        nav.backup.server_is_ready.return_value = True
        nav._send = AsyncMock(return_value=NavigationResult.SUCCEEDED)
        nav.drop_reverse_clear = Mock(return_value=True)
        self.assertEqual(await nav.back_up_for_drop(.0688), NavigationResult.SUCCEEDED)
        client, action = nav._send.await_args.args
        self.assertIs(client, nav.backup)
        self.assertAlmostEqual(action.target.x,-.0688)
        self.assertTrue(nav._idle.is_set())
        self.assertFalse(nav._busy)

    async def test_644_delayed_transforms_preserve_capture_times(self):
        import sys
        from tf2_ros import TransformException
        from jubjub_robot import bin_sorter as mod
        for delay, expected in [(0.,True),(1.11,True),(1.7,False)]:
            clock = NS(now=0.)
            used = []
            sorter = self.sorter
            sorter._ensure_camera = Mock()
            sorter._cam_info = NS(header=NS(frame_id="cam"),width=1,height=1,k=[1]*9,d=[])
            sorter._rgb_msg = None
            async def tick(dt):
                clock.now += dt
                stamp = NS(sec=1,nanosec=round(clock.now*1e9))
                sorter._rgb_msg = NS(header=NS(frame_id="cam",stamp=stamp),width=1,height=1)
            def lookup(dest, src, stamp):
                if clock.now - stamp.nanosec/1e9 < delay - 1e-6:
                    raise TransformException("future")
                used.append(stamp.nanosec)
                return NS(transform=NS(rotation=NS(x=0,y=0,z=0,w=1)))
            sorter.node = NS(get_clock=lambda:NS(now=lambda:NS(nanoseconds=10**9)),
                             tf_buffer=NS(lookup_transform=lookup))
            bridge = NS(CvBridge=lambda:NS(imgmsg_to_cv2=lambda *a,**k:None))
            with (patch.dict(sys.modules,{"cv_bridge":bridge}),
                  patch("rclpy.time.Time.from_msg",side_effect=lambda stamp:stamp,create=True),
                  patch("tf2_geometry_msgs.do_transform_point",side_effect=lambda pt,tf:pt),
                  patch.object(mod,"time",NS(monotonic=lambda:clock.now)),
                  patch.object(mod.asyncio,"sleep",new=tick),
                  patch.object(mod,"camera_floor_normal",return_value=(0,0,1)),
                  patch.object(mod,"detect_markers_drop_points_cam",return_value={0:(.22,.1,.13)})):
                result = await sorter.scan_markers(timeout_s=2.,target_ids={0})
            self.assertEqual(0 in result, expected)
            self.assertEqual(used, sorted(set(used)))
            self.assertLess(clock.now,2.16)

    async def test_admin_return_collects_with_loaded_basket_and_keeps_stopped_result(self):
        self.sorter.record("general")
        self.m.waypoint_collection = False
        self.m.state = RobotState.PATROLLING
        cmd = {"patrol_id": self.m.patrol_id}
        self.assertTrue((await self.m.accept_stop(cmd))[0])
        self.assertTrue((await self.m.accept_return(cmd))[0])
        self.m._move_until_target.side_effect = [
            (NavigationResult.PAUSED, None),
            (NavigationResult.CANCELED, self.f.target),
            (NavigationResult.SUCCEEDED, None)]
        self.m._approach_and_pick = AsyncMock()
        self.m._collect_pending_targets = AsyncMock()
        async def empty(move):
            self.sorter.bins["right"].clear()
            return True, None
        self.sorter.empty_with_approach = AsyncMock(side_effect=empty)
        await self.m.return_home("stopped")
        self.assertEqual([call.kwargs["allow_collection"] for call in
                          self.m._move_until_target.await_args_list], [False,True,True])
        self.m._approach_and_pick.assert_awaited_once()
        self.m._collect_pending_targets.assert_awaited_once()
        self.sorter.empty_with_approach.assert_awaited_once()
        self.assertEqual(self.f.adapter.events[-1], ("patrol_end", {"patrol_id":309,"result":"stopped"}))

    async def test_642_explicit_return_approaches_and_preserves_result(self):
        from jubjub_robot.bin_sorter import drop_approach_offset
        self.f._drop_setup331()
        self.m.home_sort_yaw = None
        self.m.state = RobotState.PATROLLING
        self.sorter.record("general")
        cmd = {"patrol_id": self.m.patrol_id}
        self.assertTrue((await self.m.accept_stop(cmd))[0])
        self.assertTrue((await self.m.accept_return(cmd))[0])
        async def sort(move):
            step = drop_approach_offset({3: (.430997, -.357505, .174445)})
            if not await move(*step):
                return False, "approach_failed"
            self.sorter.bins["right"].clear()
            return True, None
        self.sorter.empty_with_approach = AsyncMock(side_effect=sort)
        await self.m.return_home("stopped")
        self.sorter.empty_with_approach.assert_awaited_once()
        self.assertEqual(len(self.f.nav.goals), 1)
        self.assertEqual(self.f.adapter.events[-1], ("patrol_end", {"patrol_id":309,"result":"stopped"}))

    async def test_642_second_pause_blocks_dispatch(self):
        self.f._drop_setup331()
        self.m.home_sort_yaw = None
        self.m.state = RobotState.PATROLLING
        self.sorter.record("general")
        cmd = {"patrol_id": self.m.patrol_id}
        await self.m.accept_stop(cmd)
        await self.m.accept_return(cmd)
        blocked = []
        async def stop_before_move(move):
            result = await self.m.accept_stop(cmd)
            blocked.append((result, self.m.user_pause_event.is_set(), await move(.14,-.12)))
            return False, "interrupted"
        self.sorter.empty_with_approach = AsyncMock(side_effect=stop_before_move)
        await self.m.return_home("stopped")
        self.sorter.empty_with_approach.assert_awaited_once()
        self.assertEqual(blocked, [((True, None), True, False)])
        self.assertFalse(self.f.nav.goals)

    async def test_manual_return_can_finish_but_new_stop_interrupts(self):
        s=self.sorter
        manager=NS(stop_requested=True,navigation_inhibited=False)
        s.node=NS(manager=manager)
        s._motion_allowed=Mock(return_value=True)
        s._read_gripper_pulse=AsyncMock(return_value=657)
        self.assertEqual(await s._transfer_grip('right','lift'),657)
        manager.stop_requested=False
        async def stop():
            manager.stop_requested=True
            return 657
        s._read_gripper_pulse=AsyncMock(side_effect=stop)
        self.assertIsNone(await s._transfer_grip('left','exit'))

    async def test_lidar_recovery_does_not_reuse_a_pre_disconnect_grip_reply(self):
        from jubjub_robot.bin_sorter import LIDAR_FAULTS
        s=self.sorter
        s.node=NS(lidar_block_reason=lambda: next(iter(LIDAR_FAULTS)))
        s._motion_allowed=Mock(side_effect=[False,True,True,True])
        s.wait_sort_ready=AsyncMock(return_value=True)
        s._read_gripper_pulse=AsyncMock(side_effect=[650,663])
        self.assertEqual(await s._transfer_grip('left','exit'),663)
        s.wait_sort_ready.assert_awaited_once()
        self.assertEqual(s._read_gripper_pulse.await_count,2)

    async def test_641_miss_reacquires_before_second_pick(self):
        picker = self.f.picker
        picker.read_servo_positions = AsyncMock(side_effect=[{10:x} for x in (665,665,654,655)])
        picker.pick = AsyncMock(return_value=(True,None))
        picker.move_gripper = AsyncMock(return_value=130)
        self.f.inputs.grasp_point = AsyncMock(return_value=(dict(x=.26,y=0.,z=.04), .1, .04))
        picker.release_verified = True
        picker.deposit = AsyncMock(return_value=(True,None))
        self.m._returned_to_floor = AsyncMock(return_value=4)
        self.m._stationary_retry_target = AsyncMock(return_value=self.f.target)
        await self.m.handle_detection(self.f.target)
        self.assertEqual(picker.pick.await_count,2)
        picker.move_gripper.assert_awaited_once()
        picker.deposit.assert_awaited_once()
        self.assertFalse(self.m.stop_requested)

    async def test_missed_after_initial_contact_requires_consecutive_readings(self):
        self.m._returned_to_floor = AsyncMock(return_value=4)
        for seq, expected in [([659,665,665], "miss_on_floor"), ([665,659,665], "carry_grip_lost")]:
            self.f.picker.read_servo_positions = AsyncMock(side_effect=[{10:v} for v in seq])
            self.assertEqual(await self.m._confirm_post_lift_grip(self.f.target, "one"),(False,expected))
        self.m._returned_to_floor.assert_awaited_once()

    async def test_empty_sweep_reports_remaining_inventory_without_device_error(self):
        self.sorter.record("general")
        self.sorter.empty_with_approach = AsyncMock(return_value=(False,"right:grasp_unconfirmed"))
        await self.m.return_home("completed")
        self.assertEqual(self.f.adapter.events[-1], ("patrol_end", {"patrol_id":309, "result":"stopped"}))
        self.assertIn("오른쪽 1개 집기 미확인", self.m.phase_detail)
        self.assertEqual(self.sorter.bins["right"], ["general"])
        self.assertEqual(self.m.state, RobotState.IDLE)

    def test_zero_removal_does_not_hide_other_faults(self):
        self.sorter.record("general")
        for reason in ("right:drop_pose_unconfirmed", "right:drop_unconfirmed",
                       "right:marker_unconfirmed,servo_unavailable", "left:marker_unconfirmed"):
            self.assertIsNone(self.m._sort_report((0,1), True, reason))
        self.sorter._motion_fault = True
        self.assertIsNone(self.m._sort_report((0,1),True,"right:grasp_unconfirmed"))

    async def test_641_no_floor_keeps_hold(self):
        picker = self.f.picker
        picker.read_servo_positions = AsyncMock(side_effect=[{10:665},{10:665}])
        picker.pick = AsyncMock(return_value=(True,None))
        picker.move_gripper = AsyncMock()
        self.m._returned_to_floor = AsyncMock(return_value=None)
        with self.assertRaisesRegex(RuntimeError, "carry_grip_lost"):
            await self.m.handle_detection(self.f.target)
        picker.move_gripper.assert_not_awaited()

    async def test_633_normal_pair_no_extra_delay_or_commands(self):
        for seq, delay in [([660, 659], 1), ([665, 657, 658], 2),
                           ([650, 665, 659, 660], 3), ([None, 656, 650], 2)]:
            reader = self.f.picker.read_servo_positions = AsyncMock(side_effect=[{10:x} for x in seq])
            with patch('jubjub_robot.jubjub_manager.asyncio.sleep',new_callable=AsyncMock) as sleep:
                self.assertEqual(await self.m._confirm_post_lift_grip(self.f.target, 'one'),(True,None))
            proof = self.f.picker.post_lift_grip_evidence
            self.assertEqual(proof['samples'], tuple(seq[-2:]))
            self.assertEqual(reader.await_count, len(seq))
            self.assertEqual([c.args for c in sleep.await_args_list], [(.12,)] * delay)
            self.assertFalse(self.f.picker.deposited)

    async def test_633_no_valid_pair_no_release(self):
        for seq in ([665,665], [665,660,None], [155], [678], [None,None], [False], [float('nan')]):
            self.f.picker.read_servo_positions = AsyncMock(side_effect=[{10:x} for x in seq])
            ok,_ = await self.m._confirm_post_lift_grip(self.f.target,'one')
            self.assertFalse(ok)
            self.assertIsNone(self.f.picker.post_lift_grip_evidence)
            self.assertEqual(self.f.picker.read_servo_positions.await_count,len(seq))

    async def test_634_real_deposit_pending_only_same_side_and_no_fake_success(self):
        executor,_ = grip_fixture.GripRecheck().setup_executor([657]*4)
        executor.node.manager = self.m
        executor.pick = AsyncMock(return_value=(True,None))
        executor.ready = Mock(return_value=True)
        self.m.pick_executor = executor
        self.sorter.record('plastic')
        self.m.patrol_id = 634
        original = asyncio.sleep
        async def skip_motion(seconds):
            await original(.04 if seconds == .12 else 0)
        with patch('jubjub_robot.pick_executor.asyncio.sleep',new=skip_motion), \
             patch('jubjub_robot.pick_executor._release_change',return_value=False):
            await self.m.handle_detection(dict(self.f.target,material='general',class_name='general'))
        self.assertEqual(self.f.adapter.events[-1][1]['result'],'failed')
        self.assertEqual(self.sorter.pending_releases,{'right'})
        self.assertFalse(self.sorter.can_store('general'))
        self.assertTrue(self.sorter.can_store('plastic'))
        self.assertFalse(self.sorter.unverified_sides)
        self.assertFalse(self.m.unconfirmed_deposits)
        self._setup_sort()
        self.sorter.scan_markers = AsyncMock(return_value={0:(.2,.1,.1)})
        await self.m.return_home('completed')
        self.assertEqual(self.sorter.scan_markers.await_args.kwargs["target_ids"],{0})
        self.assertEqual(self.sorter._drop_to_side.await_args.args[0],'left')
        self.assertFalse(self.sorter.has_items())
        self.assertEqual(self.m.state,RobotState.IDLE)
        self.assertEqual(self.m.phase,'sort_partial')
        self.assertIn('오른쪽 확인 필요',self.m.phase_detail)
        self.assertIn('왼쪽 1개',self.m.phase_detail)
        self.assertTrue(self.m._move_until_target.await_args.kwargs["allow_collection"])
        self.assertEqual(self.f.adapter.events[-1],('patrol_end',{'patrol_id':634,'result':'stopped'}))
        self.assertEqual(self.sorter.pending_releases,{'right'})

    def _setup_sort(self):
        s=self.sorter
        s._move_steps=AsyncMock(return_value=True)
        s._calibrate_fk_offset=AsyncMock(return_value=True)
        s._read_gripper_pulse=AsyncMock(return_value=510)
        s._plan_drop=AsyncMock(return_value=(500,)*5)
        s._drop_to_side=AsyncMock(return_value=(True,None))
        empty=np.full((180,320,3),(200,120,40),dtype=np.uint8)
        loaded=empty.copy()
        loaded[55:125,120:205]=(20,20,230)
        s._fresh_hover_frame=AsyncMock(side_effect=[loaded,loaded]*2)

    async def test_two_confirmed_removals_reported_only_after_real_sort_checks(self):
        self._setup_sort()
        self.sorter.record('plastic')
        self.sorter.record('general')
        self.sorter.scan_markers = AsyncMock(return_value={0:(.2,.1,.1),3:(.2,-.1,.1)})
        await self.m.return_home('completed')
        self.assertEqual(self.sorter._drop_to_side.await_count,2)
        self.assertEqual(self.f.adapter.events[-1][1]['result'],'completed')
        self.assertEqual(self.m.phase,'sort_verified')
        self.assertIn('왼쪽 1개 · 오른쪽 1개',self.m.phase_detail)

    async def test_no_movement_for_only_pending_bin(self):
        self.sorter.record('general')
        self.sorter.mark_release_uncertain('general')
        self.sorter._move_steps=AsyncMock()
        self.sorter.empty_with_approach=AsyncMock()
        await self.m.return_home('completed')
        self.sorter._move_steps.assert_not_awaited()
        self.sorter.empty_with_approach.assert_not_awaited()
        self.assertEqual(self.m.phase,'sort_partial')
        self.assertEqual(self.sorter.bins['right'],['general'])
        self.assertFalse(self.sorter.can_store('general'))

    async def test_partial_never_overrides_a_servo_error_or_unknown_failure(self):
        self.sorter.mark_release_uncertain('general')
        for fault in ('servo_unavailable','drop_approach_unconfirmed','left:drop_unconfirmed','new_failure'):
            self.assertIsNone(self.m._sort_report((1,0),True,fault))
        self.m._arm_fault=True
        self.assertIsNone(self.m._sort_report((1,0),True,None))

    async def test_632_634_approach_only_after_primary_reach_no_cached_release(self):
        for pair, expected in [
            ([(12,(.3825717803,-.0026310844,.1689872992)),(7,(.3861903074,-.0015211321,.1832892705))], True),
            ([(14,(.34890018933,.0264912298,.168730149)),(8,(.35381794872,.030843026,.17804172885))], True),
            ([(12,(.382,-.003,.169)),(7,(.389,-.002,.208))], False),
            ([(12,(.382,-.003,.169)),(7,(.509,-.002,.169))], False)]:
            node=NS(odom_position={'x':0.,'y':0.,'yaw':0.},local_odom_ready=lambda:True)
            s=BinSorter(node)
            s.record('plastic')
            s.mark_release_uncertain('general')
            s._move_steps=AsyncMock(return_value=True)
            s._calibrate_fk_offset=AsyncMock(return_value=True)
            s._plan_drop=AsyncMock()
            scans=iter(pair)
            async def scan(**kw):
                self.assertEqual(kw['target_ids'],{0})
                count,point=next(scans)
                raw,drop,reason=marker_assessment([point]*count)
                s.last_marker_checks={0:(count,raw,reason)}
                return {}
            s.scan_markers=AsyncMock(side_effect=scan)
            move=AsyncMock(return_value=False)
            ok,_=await s.empty_with_approach(move)
            self.assertFalse(ok)
            self.assertEqual(move.await_count,int(expected))
            s._plan_drop.assert_not_awaited()
            self.assertTrue(s.has_items())

    async def test_transfer_feedback_retry_never_commands_motion(self):
        s=self.sorter
        s._move_steps=AsyncMock()
        for seq in ([659],[661,655],[None,658],[None,None],[155],[666]):
            s._read_gripper_pulse=AsyncMock(side_effect=seq)
            self.assertEqual(await s._transfer_grip('left','exit'), seq[-1])
            self.assertEqual(s._read_gripper_pulse.await_count,len(seq))
        s._move_steps.assert_not_awaited()

    async def test_transfer_stop_before_retry(self):
        s=self.sorter
        s._read_gripper_pulse=AsyncMock(side_effect=[661,655])
        s._motion_allowed=Mock(side_effect=[True,False])
        self.assertIsNone(await s._transfer_grip('left','lift'))
        self.assertEqual(s._read_gripper_pulse.await_count,1)

    async def test_631_replan_only_when_map_restored_and_no_operator_stop(self):
        for external in (False,True):
            nav,node,calls=nav_fixture.EscapeInterlock().setup_action(invalidate=True)
            read=node.navigation_grids
            initial=read()
            restored = [False]
            node.navigation_grids=lambda:initial if restored[0] else read()
            stopped=node.wait_stopped
            node.motion_ready=lambda:True
            async def recover():
                if stopped.await_count==2:
                    restored[0]=True
                    if external:
                        await nav.cancel()
                return True
            stopped.side_effect=recover
            self.assertFalse(await nav._clear_keepout_start())
            self.assertEqual(calls.count('cancel'),1)
            self.assertEqual(nav.cancel_requested,external)
            self.assertEqual(stopped.await_count,2)
            self.assertIsNone(nav.goal_handle)

    def test_stable_change_after_glare_not_global_motion(self):
        base=np.zeros((90,160),np.uint8)
        item=base.copy()
        item[52:78,60:109]=240
        def test(*images):
            frames=[(t*1_000_000,cv2.imencode('.jpg',im)[1].tobytes())
                    for t,im in zip((900,1600,1900,2200),(base,*images))]
            return _release_change(frames,1_000_000_000)
        self.assertTrue(test(base+255,item,item))
        self.assertFalse(test(item,base+255,item))
        self.assertFalse(test(base+255,base,base))
        self.assertFalse(test(base,base,item))

    def test_rim_motion_requires_coherent_outer_bands(self):
        before=cv2.GaussianBlur(np.random.default_rng(7).integers(0,256,(360,640,3),np.uint8),(9,9),0)
        moved=np.roll(before,18,axis=1)
        self.assertTrue(bin_structure_match(before,moved)['shifted'])
        center=before.copy()
        center[:,160:480]=moved[:,160:480]
        self.assertFalse(bin_structure_match(before,center)['shifted'])
        self.assertFalse(bin_structure_match(before,None)['shifted'])
