"""Patrol 627 call-site regressions. No ROS transport or physical robot."""
import asyncio
import math
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from jubjub_robot.navigator import Navigator
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_types import NavigationResult as R
from geometry_msgs.msg import PoseStamped
from test_v2_collection_pipeline import FakeInputs, FakeAdapter, make_track


class Pickup627(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_nominal_checks_alternative_and_faces_same_object(self):
        inputs = FakeInputs()
        nav = NS(approach_allowed=lambda x, y: abs(y) > .03,
                 approach_options=Mock(return_value=[(.30, .08)]))
        m = JubjubManager(FakeAdapter(), navigator=nav, inputs=inputs)
        m._move_until_target = AsyncMock(return_value=(R.SUCCEEDED, None))
        target = make_track(x=.55)
        self.assertTrue(await m._approach_target(target, 0, label="approach"))
        point = m._move_until_target.await_args.args[0]
        self.assertEqual((point["x"], point["y"]), (.30, .08))
        self.assertAlmostEqual(m._move_until_target.await_args.kwargs["yaw"],
                               math.atan2(-.08, .25))
        self.assertEqual(target["x"], .55)

    async def test_no_alternative_never_dispatches_blocked_nominal(self):
        nav = NS(approach_allowed=lambda *_: False, approach_options=lambda *_: [])
        m = JubjubManager(FakeAdapter(), navigator=nav, inputs=FakeInputs())
        m._move_until_target = AsyncMock()
        self.assertFalse(await m._approach_target(make_track(x=.55), 0, label="approach"))
        m._move_until_target.assert_not_awaited()


class Turn627(unittest.IsolatedAsyncioTestCase):
    async def test_post_spin_uses_current_pose_for_waypoint_interpolation(self):
        nav = Navigator.__new__(Navigator)
        nav.node = NS(position=dict(x=0., y=0., yaw=math.pi), motion_ready=lambda: True,
                      manager=NS(waypoint_collection=False, navigation_inhibited=False))
        nav.cancel_requested = False
        nav.spin = NS(server_is_ready=lambda: True)
        nav.through = NS(server_is_ready=lambda: True)
        def pose(x,y,yaw):
            p=PoseStamped();p.pose.position.x=float(x);p.pose.position.y=float(y)
            p.pose.orientation.z=math.sin(yaw/2);p.pose.orientation.w=math.cos(yaw/2)
            return p
        nav._pose = Mock(side_effect=pose)
        # Small correction does not need a corridor change, but must still refresh interpolation.
        async def send(client, goal):
            if client is nav.spin:
                nav.node.position = dict(x=.025, y=0., yaw=0.)
            return R.SUCCEEDED
        nav._send = AsyncMock(side_effect=send)
        self.assertEqual(await nav._patrol_leg(4., 0.), R.SUCCEEDED)
        poses = nav._send.await_args.args[1].poses
        count = len(poses)
        self.assertGreater(count, 1)
        self.assertAlmostEqual(poses[0].pose.position.x, .025 + 3.975/count)
        self.assertEqual((poses[-1].pose.position.x,poses[-1].pose.position.y), (4., 0.))

    async def test_quarter_metre_correction_restarts_entire_corridor_route(self):
        from pathlib import Path
        from unittest.mock import patch
        nav = Navigator.__new__(Navigator)
        node = NS(position=dict(x=0.,y=0.,yaw=math.pi),map_grid=None,
                  keepout_mask=None,global_costmap=None,motion_ready=lambda:True,
                  manager=NS(waypoint_collection=False,navigation_inhibited=False))
        nav.node,nav.tree_dir = node,Path(".")
        nav._busy=nav._faulted=False
        nav._idle=asyncio.Event()
        nav._corridor_grid=nav.corridors=None
        nav._failed_legs=[]
        nav.client=NS(server_is_ready=lambda:True)
        nav.through=NS(server_is_ready=lambda:True)
        nav.spin=NS(server_is_ready=lambda:True)
        nav._resolve_patrol_goal=lambda start,goal:goal
        nav._pose=lambda *args:PoseStamped()
        origins=[]
        def route(_corridor,start,goal):
            origins.append(start)
            return [goal]
        async def send(client,goal):
            if client is nav.spin:
                node.position=dict(x=.20,y=-.15,yaw=0.)
            return R.SUCCEEDED
        nav._send=AsyncMock(side_effect=send)
        with patch("jubjub_robot.navigator.corridor_route",side_effect=route):
            self.assertEqual(await nav.go_patrol(4.,0.),R.SUCCEEDED)
        self.assertEqual(origins,[(0.,0.),(.20,-.15)])
        self.assertEqual([c.args[0] for c in nav._send.await_args_list],[nav.spin,nav.through])

    async def test_post_spin_missing_fresh_costmap_does_not_send_navigation(self):
        nav=Navigator.__new__(Navigator)
        nav.node=NS(position=dict(x=0.,y=0.,yaw=math.pi),motion_ready=lambda:True,
                    manager=NS(waypoint_collection=False))
        nav.cancel_requested=False
        nav.spin=nav.through=NS(server_is_ready=lambda:True)
        nav._send=AsyncMock(return_value=R.SUCCEEDED)
        nav._fresh_navigation=AsyncMock(return_value=None)
        self.assertEqual(await nav._patrol_leg(4.,0.),R.FAILED)
        self.assertEqual(nav._send.await_count,1)


if __name__ == "__main__":
    unittest.main()
