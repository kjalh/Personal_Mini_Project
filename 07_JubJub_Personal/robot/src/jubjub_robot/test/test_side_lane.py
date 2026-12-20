import unittest
import math
import sys
import asyncio
from collections import deque
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, AsyncMock, patch
import numpy as np
import test_return648
from test_v2_collection_pipeline import FakeAdapter
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.navigation_geometry import narrow_lane, jump_anchor
from jubjub_robot.robot_types import NavigationResult as R


class SideLane(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        f=test_return648.Return648()
        f.setUp()
        self.n=f.nav
        self.g=f.grids
        self.n.node.position.update(x=3.22,y=.35,yaw=1.57)
        self.n.node.odom_position=self.n.node.position.copy()
        self.n.node.get_clock=lambda:NS(now=lambda:NS(nanoseconds=1,to_msg=lambda:1))
        self.n.client=NS(server_is_ready=lambda:True)
        self.n.tree_dir=Path(".")
        self.n._pose=lambda *a:a
        self.n._lane_speed=Mock()
        self.n._patrol_leg=AsyncMock(return_value=R.SUCCEEDED)

    def test_centered_whole_corridor(self):
        c,g,yaw=narrow_lane(self.g[0],(3.085,.35),(3.1,2.))
        self.assertAlmostEqual(c,3.085)
        self.assertIsNone(g)
        self.assertAlmostEqual(yaw,math.pi/2)

    def test_recenter_after_pick_both_directions(self):
        for end,sign in ((2.,1),(.25,-1)):
            c,g,yaw=narrow_lane(self.g[0],(3.245,1.30),(3.085,end))
            self.assertAlmostEqual(g[0],3.085)
            self.assertAlmostEqual(g[1],1.30+sign*.23)
            self.assertAlmostEqual(yaw,sign*math.pi/2)

    def test_no_wide_or_cross_room_or_unknown(self):
        self.assertIsNone(narrow_lane(self.g[0],(0.,0.),(3.,2.)))
        self.assertIsNone(narrow_lane(self.g[2],(3.,.35),(3.,2.)))
        self.g[0].cells[57,85]=-1
        self.assertIsNone(narrow_lane(self.g[0],(3.085,.35),(3.085,2.)))

    async def test_cancel_during_gate_restores_limit(self):
        self.assertEqual(await self.n._corridor_leg(3.085,2.),R.CANCELED)
        self.n._send.assert_awaited_once()
        self.n._patrol_leg.assert_not_awaited()
        self.assertEqual([i.args[0] for i in self.n._lane_speed.call_args_list],[True,False])

    async def test_gate_then_one_goal(self):
        self.n._send.return_value=R.SUCCEEDED
        self.n._fresh_navigation.return_value=dict(x=3.085,y=.58,yaw=1.57)
        self.assertEqual(await self.n._corridor_leg(3.085,2.),R.SUCCEEDED)
        self.n._patrol_leg.assert_awaited_once_with(3.085,2.,single=True)

    async def test_blocked_gate_never_force_precise_goal(self):
        self.g[3].cells[:]=254
        await self.n._corridor_leg(3.085,2.)
        self.n._send.assert_not_awaited()

    def test_speed_command_yields_to_other_limits(self):
        del self.n._lane_speed
        self.n._lane_speed_active=False
        pub=self.n._lane_speed_pub=Mock(topic_name="/speed_limit")
        self.n.node.count_publishers=Mock(return_value=2)
        self.n._lane_speed(True)
        pub.publish.assert_not_called()
        self.n.node.count_publishers.return_value=1
        with patch.dict(sys.modules,{"nav2_msgs.msg":NS(SpeedLimit=lambda:NS(header=NS()))}):
            self.n._lane_speed(True)
            self.n._lane_speed(False)
        self.assertEqual([v.args[0].speed_limit for v in pub.publish.call_args_list],[40.,0.])

    def test_map_jump(self):
        p=dict(x=2.958,y=3.518,yaw=1.57)
        q=dict(x=1.877,y=4.446,yaw=1.57)
        h=deque([(1,p,p)])
        self.assertIsNotNone(jump_anchor(h,(100000001,q,p)))
        self.assertIsNone(jump_anchor(h,(100000001,q,q)))

    async def test_jump_stop_then_recheck_without_reseed(self):
        n=self.n.node
        m=JubjubManager(FakeAdapter(),navigator=NS(),inputs=n)
        m.patrol_id=650
        p=dict(x=2.958,y=3.518,yaw=1.57)
        q=dict(x=1.877,y=4.446,yaw=1.57)
        n.set_initial_pose=Mock()
        n.paired_pose=Mock(side_effect=[(1,p,p),(2,q,p),(3,p,p),(300000003,p,p)])
        n.navigation_snapshot=lambda _:p
        stopped=asyncio.Event()
        async def drive(*args):
            await stopped.wait()
            return R.CANCELED
        m.navigator.go_patrol=drive
        m.navigator.cancel=AsyncMock(side_effect=stopped.set)
        self.assertEqual(await asyncio.wait_for(m._own_move(dict(seq=1,x=3.,y=4.),True,None,False),2),(R.PAUSED,None))
        m.navigator.cancel.assert_awaited_once()
        n.set_initial_pose.assert_not_called()
        self.assertEqual(n.wait_stopped.await_count,2)
