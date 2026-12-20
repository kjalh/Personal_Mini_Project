import unittest
from unittest.mock import Mock
from jubjub_robot.jubjub_manager import JubjubManager,RobotState
from test_server_protocol import FakeAdapter,FakeInputs,ControllableNavigator


class ResetWithArmFault(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.adapter=FakeAdapter()
        self.inputs=FakeInputs(position=dict(x=2.,y=1.,yaw=.5))
        self.m=JubjubManager(self.adapter,ControllableNavigator(),None,self.inputs)
        self.m.state=RobotState.ERROR
        self.m._arm_fault=True
        self.m.pose_reset_wait_s=.02
        def converge(x,y,yaw):
            self.inputs.position=dict(x=x,y=y,yaw=yaw)
        self.inputs.set_initial_pose=Mock(side_effect=converge)
        self.command=dict(type='pose_reset',message_id='reset-arm-fault',
                          data=dict(position=dict(x=0.,y=0.,yaw=0.)))

    async def test_idle_arm_fault_does_not_block_pose_but_fault_is_preserved(self):
        await self.m.handle_pose_reset(self.command)
        self.inputs.set_initial_pose.assert_called_once_with(0.,0.,0.)
        self.assertEqual(self.adapter.acks[-1],('reset-arm-fault',True,None))
        self.assertTrue(self.m._arm_fault)

    async def test_motion_owner_still_blocks_pose_publication(self):
        self.m._motion_idle.clear()
        await self.m.handle_pose_reset(self.command)
        self.inputs.set_initial_pose.assert_not_called()
        self.assertEqual(self.adapter.acks[-1],('reset-arm-fault',False,'moving'))

    async def test_active_patrol_still_blocks_pose_publication(self):
        self.m.state=RobotState.PICKING
        await self.m.handle_pose_reset(self.command)
        self.inputs.set_initial_pose.assert_not_called()
        self.assertEqual(self.adapter.acks[-1],('reset-arm-fault',False,'moving'))
