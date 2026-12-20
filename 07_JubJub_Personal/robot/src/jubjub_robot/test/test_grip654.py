"""#654: closed readings can represent a thin load. ROS transport is stubbed."""
import unittest
import asyncio
import numpy as np
from test_patrol_goal import grid
from unittest.mock import AsyncMock, Mock, patch
import test_field_patrol as field
import test_grip_retry_side as grip


class Grip654(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        f=field.FieldPatrol()
        f.setUp()
        self.f=f
        p,_=grip.GripRecheck().setup_executor([665]*8)
        self.p=f.m.pick_executor=p
        p.node.manager=f.m
        p.pick=AsyncMock(return_value=(True,None))
        p.pick_contact=665
        p.ready=Mock(return_value=True)
        f.inputs.wait_stopped=AsyncMock(return_value=True)
        f.m._returned_to_floor=AsyncMock(return_value=None)
        f.m._marginal_visual=AsyncMock(return_value="held")

    async def run_case(self, release=True):
        real_sleep=asyncio.sleep
        async def short(delay):
            await real_sleep(.03 if delay==.12 else 0)
        with patch("jubjub_robot.pick_executor.asyncio.sleep",new=short), patch("jubjub_robot.pick_executor._release_change",return_value=release):
            await self.f.m.handle_detection(self.f.target)
        self.assertFalse(self.f.m.stop_requested)
        self.assertFalse(self.f.m._arm_fault)
        self.assertEqual(self.f.adapter.events[-1][0],"pick_result")

    async def test_671_lift_and_transfer_without_patrol_stop(self):
        for seq in ([660,661,660,661], [664]*4, [664,665,664,665,664,665,665,664]):
            with self.subTest(seq=seq):
                self.setUp()
                self.p.pick_contact = seq[1]
                self.p.read_servo_positions = grip.GripRecheck().setup_executor(seq)[0].read_servo_positions
                await self.run_case()
                self.p.move_gripper.assert_awaited_once_with(130)
                self.assertTrue(self.f.sorter.has_items())
                self.assertEqual(self.f.m._marginal_visual.await_count, int(665 in seq))

    async def test_665_visually_held_transfer(self):
        await self.run_case()
        self.p.move_gripper.assert_awaited_once_with(130)
        self.assertTrue(self.f.sorter.has_items())

    async def test_uncertain_release_does_not_stop_or_count(self):
        self.f.m._marginal_visual.return_value="unknown"
        await self.run_case(False)
        self.p.move_gripper.assert_awaited_once_with(130)
        self.assertFalse(self.f.sorter.has_items())
        self.assertIn("left",self.f.sorter.pending_releases)

    async def test_floor_retry_exhaustion_resumes(self):
        m=self.f.m
        m._marginal_visual.return_value="floor"
        m._stationary_retry_target=AsyncMock(return_value=None)
        m._side_retry_target=AsyncMock(return_value=None)
        await self.run_case()
        self.assertFalse(self.f.sorter.has_items())
        m._stationary_retry_target.assert_awaited_once()
        m._side_retry_target.assert_awaited_once()

    async def test_image_votes_exclude_wall_edge_wrong_box_and_duplicates(self):
        f=self.f
        del f.m._marginal_visual
        f.inputs.begin_observation=Mock()
        f.inputs.observation_after_ns=10
        f.inputs.map_grid=grid(np.zeros((30,30),dtype=int))
        f.target.update(x=1.,y=1.)
        async def classify(box,times=(11,12,13)):
            f.inputs.candidate_frames=[[dict(stamp=dict(sec=0,nanosec=t),class_id=1,confidence=.85,
                                            bbox=box,has_depth=False)] for t in times]
            return await f.m._marginal_visual(f.target)
        b=f.target["bbox"]
        self.assertEqual(await classify(b),"floor")
        self.assertEqual(await classify(b,(9,11,11)),"unknown")
        self.assertEqual(await classify([0,179,160,304]),"unknown")
        self.assertEqual(await classify([370,179,480,304]),"unknown")
        self.assertEqual(await classify([185,180,215,204]),"unknown")
        self.assertEqual(await classify([125,100,425,359]),"held")
        f.inputs.map_grid.data[10*30+10]=100
        self.assertEqual(await classify(b),"unknown")

    async def test_stop_during_visual_blocks_transfer(self):
        async def stop(_):
            self.f.m.stop_event.set()
            return "held"
        self.f.m._marginal_visual.side_effect=stop
        ok,reason=await self.f.m._confirm_post_lift_grip(self.f.target,"a")
        self.assertEqual((ok,reason),(False,"arm_interrupted"))
        self.p.move_gripper.assert_not_awaited()
