import unittest
from unittest.mock import Mock,AsyncMock,patch
import cv2
import numpy as np
from jubjub_robot.bin_sorter import BinSorter,bin_structure_match


def scene():
    rng=np.random.default_rng(34)
    a=np.full((360,640,3),110,np.uint8)
    for x1,x2 in ((0,128),(512,640)):
        noise=rng.integers(30,220,(169,x2-x1),dtype=np.uint8)
        a[162:331,x1:x2]=noise[:,:,None]
    a[90:310,180:440]=(20,150,235)
    return a


class BinViewRecovery(unittest.IsolatedAsyncioTestCase):
    def test_changed_contents_with_same_both_rims(self):
        before=scene();after=before.copy()
        after[90:310,180:440]=(160,165,170)
        result=bin_structure_match(before,after)
        self.assertTrue(result['ok'])
        self.assertGreaterEqual(min(result['left'],result['right']),3)

    def test_no_rim_proof_while_occluded_shifted_or_one_sided(self):
        before=scene()
        for after in (np.full_like(before,140),np.roll(before,45,axis=0),np.roll(before,35,axis=1)):
            self.assertFalse(bin_structure_match(before,after)['ok'])
        one=before.copy();one[:,512:]=140
        self.assertFalse(bin_structure_match(before,one)['ok'])

    def test_no_features_and_bad_shape(self):
        before=np.full((360,640,3),100,np.uint8)
        self.assertFalse(bin_structure_match(before,before)['ok'])
        self.assertFalse(bin_structure_match(before,None)['ok'])
        self.assertFalse(bin_structure_match(before,before[:300])['ok'])

    async def test_recovered_structure_retries_next_slot_before_drop(self):
        before=scene();reopened=before.copy();reopened[90:310,180:440]=140
        blank=np.full_like(before,100)
        sorter=BinSorter(None);sorter.record('general')
        sorter._move_steps=AsyncMock(return_value=True)
        sorter.scan_for_sides=AsyncMock(return_value={3:(.24,-.05,.14)})
        sorter._plan_drop=AsyncMock(return_value=(500,)*5)
        sorter._fresh_hover_frame=AsyncMock(side_effect=[before,blank,reopened,reopened,blank])
        sorter._read_gripper_pulse=AsyncMock(side_effect=[650,620])
        sorter._drop_to_side=AsyncMock(return_value=(True,None))
        with patch('jubjub_robot.bin_sorter.bin_change_visible',return_value=True):
            self.assertEqual(await sorter.empty_at_home(),(True,None))
        targets=[t for call in sorter._move_steps.call_args_list for t,d in call.args]
        self.assertEqual(targets.count(130),2)
        self.assertEqual(sorter._read_gripper_pulse.await_count,2)
        sorter._drop_to_side.assert_awaited_once()
        self.assertFalse(sorter.has_items())

    async def test_structural_recovery_does_not_override_pose_failure(self):
        from types import SimpleNamespace
        before=scene();reopened=before.copy();reopened[90:310,180:440]=140
        blank=np.full_like(before,100)
        sorter=BinSorter(SimpleNamespace());sorter.record('general')
        sorter._move_steps=AsyncMock(return_value=True)
        sorter.scan_for_sides=AsyncMock(return_value={3:(.24,-.05,.14)})
        sorter._plan_drop=AsyncMock(return_value=(500,)*5)
        sorter._fresh_hover_frame=AsyncMock(side_effect=[before,blank,reopened])
        sorter._read_gripper_pulse=AsyncMock(return_value=650)
        sorter._read_positions=AsyncMock(return_value=None)
        sorter._motion_allowed=Mock(return_value=True)
        sorter._drop_to_side=AsyncMock()
        self.assertEqual(await sorter.empty_at_home(),(False,'bin_recovery_pose_unconfirmed'))
        self.assertTrue(sorter._motion_fault)
        sorter._drop_to_side.assert_not_awaited()

