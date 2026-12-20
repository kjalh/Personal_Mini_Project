import math
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import numpy as np
from test_patrol_goal import grid
from test_v2_collection_pipeline import FakeInputs, FakeAdapter, make_track
from jubjub_robot.navigator import Navigator
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.patrol_goal import Grid
from jubjub_robot.navigation_geometry import escape_plan, escape_turn
from jubjub_robot.robot_types import NavigationResult as R


class Return648(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        def msg(frame="map"):
            m = grid(np.zeros((100,100), dtype=int))
            m.info.resolution = .05
            m.info.origin.position.x = -1.19
            m.info.origin.position.y = -1.89
            m.header.frame_id = frame
            return m
        mask = msg()
        mask.data.reshape(100,100)[53:73,91:] = 100
        mask.data.reshape(100,100)[53:73,:80] = 100
        self.grids = Grid(mask), Grid(msg()), Grid(msg()), Grid(msg("odom"),frame="odom")
        p = dict(x=3.2454840092,y=1.3083433876,yaw=math.radians(90.8))
        n = self.nav = Navigator.__new__(Navigator)
        n.node = NS(position=p, odom_position=p.copy(), keepout_mask=mask,
                    wait_stopped=AsyncMock(return_value=True), navigation_grids=lambda:self.grids,
                    get_clock=lambda:NS(now=lambda:NS(nanoseconds=123)), motion_ready=lambda:True)
        n._fresh_navigation = AsyncMock(return_value=p)
        n.cancel_requested = False
        n.spin = NS(server_is_ready=lambda:True)
        n._send = AsyncMock(return_value=R.CANCELED)

    async def test_center_passes_without_recovery_motion(self):
        n = self.nav
        self.assertFalse(n.preferred_pick_start(n.node.position))
        self.assertIsNone(escape_plan(*self.grids,n.node.position,n.node.odom_position))
        self.assertTrue(await n._clear_keepout_start())
        n._fresh_navigation.assert_awaited_once_with(123)
        n._send.assert_not_awaited()

    async def test_physical_block_remains(self):
        self.grids[3].cells[63,88] = 254
        self.assertFalse(await self.nav._clear_keepout_start())
        self.nav._send.assert_not_awaited()

    async def test_stale_snapshot(self):
        self.nav._fresh_navigation.return_value = None
        self.assertFalse(await self.nav._clear_keepout_start())
        self.nav._send.assert_not_awaited()

    async def test_turn_only_if_needed_cancel_no_translation(self):
        n = self.nav
        n.node.position["x"] = n.node.odom_position["x"] = 3.38
        self.assertIsNone(escape_plan(*self.grids,n.node.position,n.node.odom_position))
        self.assertIsNotNone(escape_turn(*self.grids,n.node.position,n.node.odom_position))
        self.assertFalse(await n._clear_keepout_start())
        self.assertIs(n._send.await_args.args[0],n.spin)
        n._send.assert_awaited_once()

    async def test_pick_prefers_clear_margin(self):
        nav = NS(approach_allowed=lambda *_:True,preferred_pick_start=lambda _:False,
                 approach_options=lambda *_:[(.30,.08)])
        m = JubjubManager(FakeAdapter(),navigator=nav,inputs=FakeInputs())
        m._move_until_target = AsyncMock(return_value=(R.SUCCEEDED,None))
        self.assertTrue(await m._approach_target(make_track(x=.55),0,label="approach"))
        self.assertEqual(m._move_until_target.await_args.args[0]["y"],.08)
