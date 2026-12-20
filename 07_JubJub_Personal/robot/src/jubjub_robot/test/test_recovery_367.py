import unittest
from unittest.mock import AsyncMock
import test_field_patrol as fixtures
from jubjub_robot.robot_types import NavigationResult

class RecoveryEntry(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture=fixtures.FieldPatrol();fixture.setUp()
        self.m,self.inputs,self.sorter=fixture.m,fixture.inputs,fixture.sorter
        self.m.home_sort_yaw=0.
        self.sorter.record('general')
        self.inputs.motion_ready=lambda:False
        # Map freshness masks the underlying lidar failure in the old gate.
        self.inputs.motion_block_reason=lambda:'pose_or_battery_unavailable'
        self.inputs.lidar_block_reason=lambda:'lidar_unhealthy'

    async def test_waits_before_alignment_when_map_is_stale_from_lidar(self):
        order=[]
        async def recover():
            order.append('recover')
            self.inputs.motion_ready=lambda:True
            self.inputs.lidar_block_reason=lambda:None
            return True
        async def align(*args):
            self.assertTrue(self.inputs.motion_ready())
            order.append('align')
            return NavigationResult.SUCCEEDED
        self.sorter.wait_sort_ready=AsyncMock(side_effect=recover)
        self.m._align_for_sort=AsyncMock(side_effect=align)
        self.sorter.empty_at_home=AsyncMock(return_value=(True,None))
        await self.m.return_home('completed')
        self.assertEqual(order,['recover','align'])
        self.sorter.wait_sort_ready.assert_awaited_once()
        self.sorter.empty_at_home.assert_awaited_once()

    async def test_no_map_alignment_or_release_if_recovery_cannot_confirm(self):
        self.sorter.wait_sort_ready=AsyncMock(return_value=False)
        self.m._align_for_sort=AsyncMock()
        self.sorter.empty_at_home=AsyncMock()
        await self.m.return_home('completed')
        self.m._align_for_sort.assert_not_awaited()
        self.sorter.empty_at_home.assert_not_awaited()
        self.assertTrue(self.sorter.has_items())
