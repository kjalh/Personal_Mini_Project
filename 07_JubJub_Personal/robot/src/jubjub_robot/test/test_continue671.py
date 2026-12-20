import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_field_patrol as field
import test_grip_retry_side as grip
from jubjub_robot.jubjub_manager import RobotState
from jubjub_robot.robot_types import NavigationResult


class Continue671(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        f = field.FieldPatrol()
        f.setUp()
        self.f, self.m, self.s = f, f.m, f.sorter
        f.inputs.wait_stopped = AsyncMock(return_value=True)
        f.nav.plan = Mock(return_value=[])
        self.m.points = [dict(seq=n,x=n,y=0.) for n in (1,2)]

    async def test_uncertain_left_then_second_waypoint_and_right_drop(self):
        f,m,s = self.f,self.m,self.s
        f.picker.release_retracted = True
        f.picker.deposit = AsyncMock(return_value=(False, "deposit_grip_lost"))
        m._pick_visual_status = AsyncMock(return_value="held")
        m._returned_to_floor = AsyncMock(return_value=None)
        visits = []
        async def visit(point):
            visits.append(point["seq"])
            if point["seq"] == 1:
                await m.handle_detection(f.target)
            else:
                s.record("general")
            return NavigationResult.SUCCEEDED
        async def unload(move):
            self.assertEqual(s.sortable_sides(), ["right"])
            s.bins["right"].pop()
            return True,None
        s.empty_with_approach = AsyncMock(side_effect=unload)
        m._visit_point = visit
        await m.run_patrol()
        self.assertEqual(visits,[1,2])
        self.assertEqual(s.pending_releases,{"left"})
        self.assertFalse(m._arm_fault)
        self.assertEqual(m.phase,"sort_partial")
        self.assertEqual(f.adapter.events[-1],("patrol_end",{"patrol_id":309,"result":"stopped"}))
        s.empty_with_approach.assert_awaited_once()

    async def test_skipped_route_still_unloads(self):
        self.s.record("plastic")
        self.m._visit_point = AsyncMock(return_value=NavigationResult.FAILED)
        async def empty(move):
            self.s.bins["left"].clear()
            return True,None
        self.s.empty_with_approach = AsyncMock(side_effect=empty)
        await self.m.run_patrol()
        self.s.empty_with_approach.assert_awaited_once()
        self.assertFalse(self.s.has_items())
        self.assertEqual(self.f.adapter.events[-1][1]["result"],"stopped")
        self.assertFalse(any(k=="error" for k,_ in self.f.adapter.events))

    async def test_confirmed_stop_after_approach_exhausted(self):
        self.s.record("general")
        self.s.empty_with_approach = AsyncMock(return_value=(False,"drop_approach_budget_exhausted"))
        await self.m.return_home("completed")
        self.assertEqual(self.m.state,RobotState.IDLE)
        self.assertEqual(self.m.phase,"sort_partial")
        self.assertTrue(self.s.has_items())

    async def test_partial_does_not_hide_motion_fault(self):
        self.s.record("general")
        self.s._motion_fault = True
        self.assertIsNone(self.m._sort_report((0,1),True,"drop_approach_unconfirmed",approach_stopped=True))

    async def test_manual_return_in_travel_pose_does_not_move_arm(self):
        self.m._start_manual_return()
        await self.m._prepare_view(False)
        self.assertFalse(self.f.picker.views)

    async def test_marginal_or_gap_transfer(self):
        for seq,change,expected in [
                ([665,665,664],True,True), ([664,665,665],False,False),
                ([None,None,659,659],True,True), ([659,None,None,660],True,True)]:
            with self.subTest(seq=seq):
                e,_=grip.GripRecheck().setup_executor(seq)
                e.pick_contact=661
                e.arm_motion_unresolved=False
                with patch("jubjub_robot.pick_executor.asyncio.sleep",new_callable=AsyncMock), patch(
                        "jubjub_robot.pick_executor._release_change",return_value=change):
                    self.assertEqual(await e.deposit("plastic"),
                                     (True,None) if expected else (False,"deposit_grip_unconfirmed"))
                e.move_gripper.assert_awaited_once_with(130)
                self.assertTrue(e.release_retracted)

    async def test_arm_feedback_missing_twice_no_republish(self):
        e,pub=grip.GripRecheck().setup_executor([])
        e.read_servo_positions=AsyncMock(side_effect=[None,None,{1:501}])
        with patch("jubjub_robot.pick_executor.asyncio.sleep",new_callable=AsyncMock):
            self.assertEqual(await e._confirm_arm((1,),(500,),"lift"),{1:501})
        pub.publish.assert_not_called()

    async def test_alignment_failure_only_retries_after_stop(self):
        self.s.record("plastic")
        self.m.home_sort_yaw=3.14
        self.m._align_for_sort=AsyncMock(side_effect=[NavigationResult.FAILED, NavigationResult.SUCCEEDED])
        self.s.empty_with_approach=AsyncMock(return_value=(False,"left:marker_unconfirmed"))
        await self.m.return_home("completed")
        self.assertEqual(self.m._align_for_sort.await_count,2)
        self.s.empty_with_approach.assert_awaited_once()
        self.assertEqual(self.m.phase,"sort_partial")

    async def test_canceled_approach_must_stop(self):
        await self.m._confirm_canceled_approach()
        self.f.inputs.wait_stopped.return_value=False
        with self.assertRaisesRegex(RuntimeError,"navigation_stop_unconfirmed"):
            await self.m._confirm_canceled_approach()

    async def test_lift_gap_requires_two_new_samples(self):
        e,_=grip.GripRecheck().setup_executor([None,None,663,664])
        self.m.pick_executor=e
        e.node.manager=self.m
        self.assertEqual(await self.m._confirm_post_lift_grip(self.f.target,"671"),(True,None))
        self.assertEqual(e.post_lift_grip_evidence["samples"],(663,664))

    async def test_missing_before_release_never_overridden_by_marginal_carry(self):
        e,_=grip.GripRecheck().setup_executor([665,665,None,None,None])
        e.pick_contact=661
        with patch("jubjub_robot.pick_executor.asyncio.sleep",new_callable=AsyncMock):
            self.assertEqual(await e.deposit("plastic"),(False,"carry_feedback_unconfirmed"))
        e.move_gripper.assert_not_awaited()
