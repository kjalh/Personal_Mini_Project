import asyncio
import unittest
from unittest.mock import AsyncMock, Mock
from jubjub_robot.jubjub_manager import JubjubManager, RobotState
from jubjub_robot.bin_sorter import BinSorter
from test_v2_collection_pipeline import FakeAdapter, FakeNavigator, FakeInputs, FakePickExecutor, make_track


class Return668(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.arm = FakePickExecutor()
        self.inputs = FakeInputs()
        self.inputs.begin_observation = Mock()
        self.arm.prepare_mid_view = AsyncMock(return_value=True)
        self.m = JubjubManager(FakeAdapter(), FakeNavigator(), self.arm, self.inputs,
                               bin_sorter=BinSorter(node=None))
        self.m.patrol_id = 668
        self.m.home = dict(x=-2., y=0.)
        self.m.state = RobotState.PATROLLING
        self.data = {"patrol_id":668}
        self.m.adapter.send_command_ack = AsyncMock()

    async def test_pause_between_record_and_ack(self):
        m = self.m
        await m._prepare_view(True)
        m._pick_visual_status = AsyncMock(return_value="held")
        async def send(kind, payload):
            if kind == "pick_result":
                self.assertEqual(payload["result"],"collected",payload)
                self.assertTrue(m.bin_sorter.has_items())
                self.assertTrue((await m.accept_stop(self.data))[0])
        m.adapter.send_event = send
        await m.handle_detection(make_track(12, material="general"))
        restore = asyncio.create_task(m._prepare_view(False))
        await asyncio.sleep(.01)
        self.assertFalse(restore.done())
        await m.handle_command(dict(type="patrol_return",data=self.data,message_id="668"))
        m.adapter.send_command_ack.assert_awaited_once_with("668",True,None)
        self.assertFalse(m.stop_requested)
        await asyncio.wait_for(restore,.5)
        self.assertEqual(self.arm.views,[True,False])
        self.assertTrue(m.stop_requested)
        self.assertEqual(m.pause_action,"return")
        self.assertFalse(m._travel_pose_required)
        self.assertEqual(m.state,RobotState.RETURNING)
        self.assertFalse(m._return_pending)

    async def paused(self):
        await self.m._prepare_view(True)
        self.m._stowed_awaiting_travel=True
        await self.m.accept_stop(self.data)

    async def test_fault_or_incomplete_stow_blocked(self):
        await self.paused()
        for attr,value in [("_arm_fault",True),("_stowed_awaiting_travel",False)]:
            setattr(self.m,attr,value)
            self.assertEqual(await self.m.accept_return(self.data),(False,"arm_inspection_required"))
            setattr(self.m,attr,not value)
        self.assertTrue(self.m.user_pause_event.is_set())

    async def test_failed_ack_keeps_pause(self):
        await self.paused()
        self.m.adapter.send_command_ack.side_effect=ConnectionError()
        with self.assertRaises(ConnectionError):
            await self.m.handle_command(dict(type="patrol_return",data=self.data,message_id="668"))
        self.assertFalse(self.m._return_pending)
        self.assertTrue(self.m.user_pause_event.is_set())

    async def test_second_stop_cancels_pending(self):
        await self.paused()
        await self.m.accept_return(self.data)
        self.assertTrue(self.m._return_pending)
        await self.m.accept_stop(self.data)
        self.assertFalse(self.m._return_pending)
        self.assertTrue(self.m.user_pause_event.is_set())

    async def test_far_then_near(self):
        far=make_track(8,x=.47)
        near=make_track(8,x=.24)
        self.m._observe_target=AsyncMock(side_effect=[far,near])
        self.m._approach_target=AsyncMock(return_value=True)
        self.assertEqual(await self.m._confirm_for_pick(far,0),near)
        self.m._approach_target.assert_awaited_once()
        self.assertEqual(self.arm.views,[True])
        self.assertTrue(all(c.kwargs["required_count"]==2 for c in self.m._observe_target.await_args_list))

    async def test_mid_once(self):
        obj=make_track()
        self.m._observe_target=AsyncMock(side_effect=[None,None,obj])
        self.assertEqual(await self.m._confirm_for_pick(obj,0),obj)
        self.arm.prepare_mid_view.assert_awaited_once()

    async def test_668_different_plastic_is_next_candidate_not_a_pick(self):
        m=self.m
        m.image_size=(640,360)
        self.inputs.position=self.inputs.odom_position=dict(x=1.538,y=-.17,yaw=.17)
        active=make_track(2,x=1.504,y=.060,z=.12)
        prior=dict(make_track(8,62,x=2.083,y=.159,z=.101),bbox=[120,116,206,173])
        other=dict(make_track(8,63,x=2.086,y=.166,z=.099),bbox=[118,115,208,173])
        m.previous_track_frames.append([prior])
        m.latest_tracks=[other]
        m._remember_pending_tracks([make_track(6,x=1.65,y=-.17,material="general"),other])
        m._observe_target=AsyncMock(return_value=None)
        m._refine_missing_track=AsyncMock(return_value=None)
        self.assertIsNone(await m._confirm_for_pick(active,0))
        self.assertFalse(self.arm.picked)
        point=dict(x=2.44,y=.21,seq=0)
        self.assertEqual(m._pop_pending_target(point)["track_id"],8)
        self.assertEqual(m._pop_pending_target(point)["track_id"],6)

    async def test_restore_failure_never_sends_home(self):
        await self.paused()
        await self.m.accept_return(self.data)
        self.arm.prepare_view=AsyncMock(return_value=False)
        with self.assertRaisesRegex(RuntimeError,"camera_travel_failed"):
            await self.m._prepare_view(False)
        self.assertNotEqual(self.m.state,RobotState.RETURNING)
        self.assertTrue(self.m._travel_pose_required)
        self.assertFalse(self.m.navigator.goals)

    async def test_near_keeps_original_pick_view(self):
        obj=make_track()
        self.m._observe_target=AsyncMock(side_effect=[obj,obj])
        self.assertEqual(await self.m._confirm_for_pick(obj,0),obj)
        self.arm.prepare_mid_view.assert_not_awaited()
        self.assertEqual(self.arm.views,[True])
