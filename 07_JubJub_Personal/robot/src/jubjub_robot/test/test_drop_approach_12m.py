"""Actual approach policy with a deterministic planar motion/marker observation seam."""
import math
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from jubjub_robot.bin_sorter import BinSorter,marker_assessment,drop_approach_offset,MAX_ARM_REACH_M


class RangeAndTarget(unittest.TestCase):
    def test_far_but_valid_target_gets_a_bounded_progress_step(self):
        step=drop_approach_offset({0:(1.2,0.,.13)})
        self.assertIsNotNone(step)
        self.assertLessEqual(math.hypot(*step),.20000001)
        self.assertLess(math.hypot(1.2-step[0],step[1]),1.2)

    def test_release_point_is_not_pulled_onto_robot(self):
        raw=(.33,.0,.13)
        observed,release,reason=marker_assessment([raw]*3)
        self.assertEqual(observed,raw)
        self.assertIsNone(release)
        self.assertEqual(reason,'reach')

    def test_outside_range_height_or_reversed_layout_never_authorizes_movement(self):
        for points in ({0:(1.201,0.,.13)},{0:(.9,0.,.32)},
                       {0:(.8,-.1,.13),3:(.8,.1,.13)}):
            self.assertIsNone(drop_approach_offset(points))


class ReobserveEveryStep(unittest.IsolatedAsyncioTestCase):
    def make_scene(self,point=(1.2,0.,.13), *, lost_after=None,drift_after=None,no_progress=False):
        position=dict(x=0.,y=0.,yaw=0.)
        node=NS(odom_position=position,local_odom_ready=lambda:True)
        sorter=BinSorter(node)
        sorter.record('plastic')
        moves=[];scans=[];released=[]
        async def observe():
            scans.append(tuple(position.values()))
            raw=(point[0]-position['x'],point[1]-position['y'],point[2])
            if lost_after is not None and len(moves)>=lost_after:
                sorter.last_marker_checks={0:(0,None,'samples')}
                return False,'left:marker_unconfirmed'
            if drift_after is not None and len(moves)>=drift_after:
                raw=(raw[0],raw[1]+.25,raw[2])
            observed,release,reason=marker_assessment([raw]*3)
            sorter.last_marker_checks={0:(3,observed,reason)}
            if release is not None:
                # Exercise the same anchor veto used before actual drop IK.
                check=getattr(sorter,'_drop_target_matches_anchor',lambda *_:True)
                if not check(0,release):return False,'left:drop_pose_unconfirmed'
                released.append((position['x']+release[0],position['y']+release[1]))
                sorter.bins['left'].clear()
                return True,None
            return False,'left:marker_unconfirmed'
        async def move(dx,dy):
            moves.append((dx,dy))
            if not no_progress:
                position['x']+=dx;position['y']+=dy
            return True
        sorter.empty_at_home=AsyncMock(side_effect=observe)
        return sorter,move,moves,scans,released

    async def test_120cm_requires_new_observations_and_releases_at_original_world_xy(self):
        sorter,move,moves,scans,released=self.make_scene()
        self.assertEqual(await sorter.empty_with_approach(move),(True,None))
        self.assertGreater(len(moves),1)
        self.assertLessEqual(len(moves),6)
        self.assertEqual(len(scans),len(moves)+1)
        self.assertTrue(all(.08<=math.hypot(*p)<=.20000001 for p in moves))
        self.assertAlmostEqual(released[0][0],1.2)
        self.assertAlmostEqual(released[0][1],0.)

    async def test_lose_marker_after_first_move_never_uses_cached_point_to_release(self):
        sorter,move,moves,scans,released=self.make_scene(lost_after=1)
        ok,_=await sorter.empty_with_approach(move)
        self.assertFalse(ok);self.assertEqual(len(moves),1);self.assertFalse(released)
        self.assertTrue(sorter.has_items())

    async def test_observed_marker_jump_does_not_change_original_world_target(self):
        sorter,move,moves,scans,released=self.make_scene(drift_after=1)
        ok,_=await sorter.empty_with_approach(move)
        self.assertFalse(ok);self.assertEqual(len(moves),1);self.assertFalse(released)

    async def test_callback_success_without_physical_progress_is_not_retried(self):
        sorter,move,moves,scans,released=self.make_scene(no_progress=True)
        ok,_=await sorter.empty_with_approach(move)
        self.assertFalse(ok);self.assertEqual(len(moves),1);self.assertFalse(released)

    async def test_blocked_reposition_keeps_inventory_and_does_not_release(self):
        sorter,_,moves,scans,released=self.make_scene()
        move=AsyncMock(return_value=False)
        self.assertEqual(await sorter.empty_with_approach(move),(False,'drop_approach_unconfirmed'))
        move.assert_awaited_once();self.assertTrue(sorter.has_items());self.assertFalse(released)

    async def test_stale_odometry_does_not_start_reposition(self):
        sorter,_,_,_,released=self.make_scene()
        sorter.node.local_odom_ready=lambda:False
        move=AsyncMock(return_value=True)
        self.assertEqual(await sorter.empty_with_approach(move),(False,'drop_approach_odometry_unconfirmed'))
        move.assert_not_awaited();self.assertFalse(released)

    async def test_step_budget_stops_before_next_move_and_release(self):
        sorter,move,moves,scans,released=self.make_scene()
        with patch('jubjub_robot.bin_sorter.MAX_DROP_APPROACH_STEPS',1):
            self.assertEqual(await sorter.empty_with_approach(move),(False,'drop_approach_budget_exhausted'))
        self.assertEqual(len(moves),1);self.assertFalse(released)

    async def test_actual_travel_budget_is_checked_before_another_scan_or_release(self):
        sorter,move,moves,scans,released=self.make_scene()
        async def overshoot(dx,dy):
            await move(dx,dy)
            sorter.node.odom_position['x']+=.04
            return True
        with patch('jubjub_robot.bin_sorter.MAX_DROP_APPROACH_TRAVEL_M',.21):
            self.assertEqual(await sorter.empty_with_approach(overshoot),(False,'drop_approach_budget_exhausted'))
        self.assertEqual(len(moves),1);self.assertEqual(len(scans),1);self.assertFalse(released)

    async def test_time_budget_does_not_start_next_move(self):
        sorter,move,moves,scans,released=self.make_scene()
        with patch('jubjub_robot.bin_sorter.MAX_DROP_APPROACH_SECONDS',0.):
            self.assertEqual(await sorter.empty_with_approach(move),(False,'drop_approach_budget_exhausted'))
        self.assertFalse(moves);self.assertFalse(released)
