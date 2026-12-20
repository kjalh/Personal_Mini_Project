import asyncio
import math
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import numpy as np
from test_patrol_goal import grid
from jubjub_robot.patrol_goal import Grid
from jubjub_robot.navigation_geometry import footprint_clear, escape_plan, approach_positions, in_odom, escape_progress
from jubjub_robot.navigator import Navigator


class Geometry(unittest.TestCase):
    def setUp(self):
        # 5 cm mask edge would be unrealistic at .1 m, so use 2 cm cells here.
        def make(cells,frame="map"):
            msg=grid(cells)
            msg.info.resolution=.02
            msg.header.frame_id=frame
            return Grid(msg,frame=frame)
        self.make=make
        cells=np.zeros((100,100),dtype=int)
        mask=cells.copy();mask[:,:50]=100
        self.mask=self.make(mask)
        self.cost=self.make(cells.copy())
        self.static=self.make(cells.copy())
        self.local=self.make(cells.copy(),"odom")
        self.pose=dict(x=.98,y=1.,yaw=0.)
        self.odom=self.pose.copy()

    def plan(self):
        return escape_plan(self.mask,self.cost,self.static,self.local,self.pose,self.odom)

    def test_escape_requires_full_footprint_outside_not_just_center(self):
        signed,end=self.plan()
        self.assertGreater(signed,.16)
        self.assertLessEqual(signed,.30)
        self.assertTrue(footprint_clear(self.mask,end,0,0))

    def test_unknown_static_or_local_obstacle_rejects_exit(self):
        for grid_,value in [(self.static,-1),(self.static,100),(self.local,254),(self.local,255)]:
            old=grid_.cells.copy()
            grid_.cells[49,57]=value
            self.assertIsNone(self.plan())
            grid_.cells[:]=old

    def test_center_inscribed_cost_rejects_motion_even_with_clear_outline(self):
        self.local.cells[50,49]=253
        self.assertIsNone(self.plan())

    def test_mask_unknown_and_missing_full_exit_rejects(self):
        self.mask.cells[:]=100
        self.assertIsNone(self.plan())
        self.mask.cells[:]=-1
        self.assertIsNone(self.plan())

    def test_no_escape_for_a_free_start(self):
        self.pose["x"]=1.5
        self.assertIsNone(self.plan())

    def test_free_center_but_overlapping_footprint_also_gets_an_exit(self):
        self.pose["x"]=1.04
        self.assertEqual(self.mask.sample(1.04,1.),0)
        self.assertFalse(footprint_clear(self.mask,(1.04,1.),0,0))
        signed,end=self.plan()
        self.assertTrue(footprint_clear(self.mask,end,0,0))
        self.assertLessEqual(signed,.30)

    def test_physical_map_edge_is_not_free_space(self):
        self.assertFalse(footprint_clear(self.static,(.02,.02),0,64))

    def test_map_and_odom_rotation_are_distinct(self):
        result=in_odom((2.,1.),dict(x=1.,y=1.,yaw=0.),dict(x=5.,y=6.,yaw=math.pi/2))
        np.testing.assert_allclose(result,(5.,7.))

    def test_escape_guard_rejects_rotation_lateral_drift_or_reverse_progress(self):
        origin=dict(x=0.,y=0.,yaw=0.)
        for x,y,yaw in [(0.,.04,0.),(.1,0.,math.radians(6)),(-.03,0.,0.),(.4,0.,0.)]:
            self.assertFalse(escape_progress(origin,dict(x=x,y=y,yaw=yaw),.2)[0])
        self.assertTrue(escape_progress(origin,dict(x=.1,y=.01,yaw=.01),.2)[0])
        self.assertTrue(escape_progress(origin,dict(x=-.1,y=.01,yaw=.01),-.2)[0])

    def test_candidates_stay_in_arm_range_and_detour_budget(self):
        poses=approach_positions((0.,0.),(.55,0.),.22)
        self.assertGreater(len(poses),1)
        self.assertTrue(all(.2199 <= math.dist(p,(.55,0.)) <= .30 for p in poses))
        self.assertTrue(all(math.dist(p,(0.,0.)) <= .33+.35 for p in poses))
        self.assertEqual(approach_positions((0.,0.),(.55,0.),float("nan")),[])


class EscapeInterlock(unittest.IsolatedAsyncioTestCase):
    async def test_late_behavior_acceptance_keeps_cancel_and_terminal_owner(self):
        import test_navigation_cancel as fixture
        f=fixture.PendingGoalTest()
        await f.asyncSetUp()
        client=NS(send_goal_async=Mock(return_value=f.accept))
        task=asyncio.create_task(f.nav._send(client,object()))
        await asyncio.sleep(0)
        self.assertIsNone(client.send_goal_async.call_args.kwargs["feedback_callback"])
        await f.nav.cancel()
        self.assertFalse(task.done())
        f.accept.set_result(f.handle)
        await asyncio.wait_for(f.cancel_called.wait(),1.)
        await asyncio.wait_for(f.result_requested.wait(),1.)
        self.assertFalse(task.done())
        self.assertTrue(f.nav.moving)
        f.result.set_result(NS(status=5))
        self.assertEqual(await task,__import__("jubjub_robot.robot_types",fromlist=["NavigationResult"]).NavigationResult.CANCELED)
        f.handle.cancel_goal_async.assert_called_once()

    async def test_blocked_start_without_independent_local_map_never_sends_action(self):
        nav=Navigator.__new__(Navigator)
        mask=grid(np.full((20,20),100))
        nav.node=NS(position=dict(x=1.,y=1.,yaw=0.),keepout_mask=mask,
                    wait_stopped=AsyncMock(return_value=True),navigation_grids=lambda:None)
        nav._send=AsyncMock()
        self.assertFalse(await nav._clear_keepout_start())
        nav._send.assert_not_awaited()
        self.assertTrue(nav._escape_attempted)
        # A second invocation may not reset the one-attempt budget.
        self.assertFalse(await nav._clear_keepout_start())
        self.assertEqual(nav.node.wait_stopped.await_count,1)

    def setup_action(self, *, invalidate=False, no_terminal=False):
        from pathlib import Path
        g=Geometry();g.setUp()
        mask=grid(g.mask.cells);mask.info.resolution=.02
        node=NS(position=g.pose.copy(),odom_position=g.odom.copy(),keepout_mask=mask,
                manager=NS(navigation_inhibited=False),wait_stopped=AsyncMock(return_value=True))
        nav=Navigator.__new__(Navigator)
        nav.node=node
        nav.spin,nav.through,nav.client=object(),object(),object()
        nav.cancel_requested=nav._cancel_sent=nav._faulted=False
        nav._busy=True;nav._cancel_lock=asyncio.Lock();nav.goal_handle=None
        loop=asyncio.get_running_loop()
        terminal=loop.create_future()
        calls=[]
        invalid=[False]
        def cancel():
            calls.append("cancel")
            if not no_terminal and not terminal.done():terminal.set_result(NS(status=5))
            ack=loop.create_future();ack.set_result(NS(goals_canceling=[1]));return ack
        def send(goal,feedback_callback=None):
            self.assertIsNone(feedback_callback)
            calls.append(goal)
            accepted=loop.create_future()
            accepted.set_result(NS(accepted=True,get_result_async=lambda:terminal,cancel_goal_async=cancel))
            async def finish():
                await asyncio.sleep(.02)
                if invalidate:
                    invalid[0]=True
                else:
                    node.position["x"]+=goal.target.x
                    node.odom_position["x"]+=goal.target.x
                    terminal.set_result(NS(status=4))
            asyncio.create_task(finish())
            return accepted
        nav.forward=NS(server_is_ready=lambda:True,send_goal_async=send)
        nav.backup=nav.forward
        node.navigation_grids=lambda:None if invalid[0] else (g.mask,g.cost,g.static,g.local)
        nav._fresh_navigation=AsyncMock(side_effect=lambda *args:node.position.copy())
        return nav,node,calls

    async def test_exit_uses_one_owned_nav2_behavior_and_confirms_physical_stop(self):
        nav,node,calls=self.setup_action()
        self.assertTrue(await nav._clear_keepout_start())
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0].speed,.04)
        self.assertEqual(calls[0].time_allowance.sec,10)
        self.assertLessEqual(abs(calls[0].target.x),.30)
        self.assertEqual(node.wait_stopped.await_count,2)
        self.assertIsNone(nav.goal_handle)

    async def test_local_map_loss_cancels_same_owner_and_cannot_continue_route(self):
        nav,node,calls=self.setup_action(invalidate=True)
        self.assertFalse(await nav._clear_keepout_start())
        self.assertEqual(calls.count("cancel"),1)
        self.assertEqual(len(calls),2)
        self.assertTrue(nav.cancel_requested)
        self.assertIsNone(nav.goal_handle)

    async def test_missing_exit_terminal_faults_owner_without_releasing_for_another_goal(self):
        nav,node,calls=self.setup_action(invalidate=True,no_terminal=True)
        nav.EXIT_RESULT_WAIT_SECONDS=.02
        with self.assertRaisesRegex(RuntimeError,"keepout_exit_terminal_timeout"):
            await nav._clear_keepout_start()
        self.assertTrue(nav._faulted)
        self.assertEqual(calls.count("cancel"),1)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        from jubjub_robot.robot_inputs import RobotInputs
        self.read=RobotInputs.navigation_snapshot
        self.node=NS(motion_ready=lambda:True,local_odom_ready=lambda:True,
                     position=dict(x=1.,y=2.,yaw=0.),_pose_stamp_ns=9_900_000_000,
                     get_clock=lambda:NS(now=lambda:NS(nanoseconds=10_000_000_000)),
                     global_costmap=NS(header=NS(frame_id="map",stamp=NS(sec=9,nanosec=900_000_000))))

    def test_post_turn_requires_new_costmap_not_just_new_tf(self):
        self.assertIsNotNone(self.read(self.node,9_800_000_000))
        self.assertIsNone(self.read(self.node,9_950_000_000))

    def test_stale_tf_odom_or_future_map_cannot_certify_navigation(self):
        self.node._pose_stamp_ns=9_000_000_000
        self.assertIsNone(self.read(self.node))
        self.node._pose_stamp_ns=9_900_000_000
        self.node.local_odom_ready=lambda:False
        self.assertIsNone(self.read(self.node))
        self.node.local_odom_ready=lambda:True
        self.node.global_costmap.header.stamp=NS(sec=11,nanosec=0)
        self.assertIsNone(self.read(self.node))
