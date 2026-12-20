"""#651: TF lost during LiDAR restart. #653: only the other marker is visible."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
from jubjub_robot.bin_sorter import BinSorter, TRAVEL_PULSES
from jubjub_robot.pick_executor import PickExecutor


class Corridor653(unittest.IsolatedAsyncioTestCase):
    def picker(self, reasons, local=None):
        p = PickExecutor.__new__(PickExecutor)
        p.node = NS(manager=NS(stop_requested=False, shutdown_requested=False),
                    motion_ready=lambda:False, motion_block_reason=Mock(side_effect=reasons),
                    sort_local_block_reason=lambda:local, lidar_block_reason=lambda:None)
        return p

    async def test_651_lidar_then_stale_pose_then_restored(self):
        p = self.picker(["lidar_unhealthy","pose_or_battery_unavailable",None])
        with patch("jubjub_robot.pick_executor.asyncio.sleep",new_callable=AsyncMock):
            self.assertTrue(await p._wait_pausable_motion_ready())

    async def test_stale_pose_without_lidar_fault(self):
        p = self.picker(["pose_or_battery_unavailable"])
        self.assertFalse(await p._wait_pausable_motion_ready())

    async def test_low_battery_during_recovery(self):
        p = self.picker(["lidar_unhealthy","pose_or_battery_unavailable",None],"low_battery")
        with patch("jubjub_robot.pick_executor.asyncio.sleep",new_callable=AsyncMock):
            self.assertFalse(await p._wait_pausable_motion_ready())

    def sorter(self, target=3, hit=4):
        s = BinSorter(node=None)
        s._calibrate_fk_offset = AsyncMock(return_value=True)
        s._move_steps = AsyncMock(return_value=True)
        async def view(**kw):
            found = s.scan_markers.await_count == hit
            s._scan_counts = {3-target: 9}
            s.last_marker_checks.clear()
            pt = (.24,-.10 if target==3 else .10,.15)
            s.last_marker_checks[target] = (4,pt,None) if found else (0,None,"samples")
            return {target:pt} if found else {}
        s.scan_markers = AsyncMock(side_effect=view)
        return s

    async def test_653_only_plastic_seen_pan_right(self):
        s = self.sorter()
        self.assertIn(3, await s.scan_for_sides(["right"]))
        turns = [c.args[0][0][0] for c in s._move_steps.await_args_list]
        self.assertEqual(turns,[500,500,438,375,500])
        self.assertEqual(s._move_steps.await_args.args[0][0],TRAVEL_PULSES)

    async def test_left_found_early(self):
        s = self.sorter(0,3)
        self.assertIn(0,await s.scan_for_sides(["left"]))
        self.assertEqual([c.args[0][0][0] for c in s._move_steps.await_args_list],[500,500,562,500])

    async def test_no_unneeded_pan(self):
        s = self.sorter(hit=1)
        self.assertIn(3,await s.scan_for_sides(["right"]))
        s._move_steps.assert_awaited_once()

    async def test_no_guess_if_missing(self):
        s = self.sorter(hit=99)
        self.assertEqual(await s.scan_for_sides(["right"]),{})
        self.assertEqual(s.scan_markers.await_count,4)
        self.assertEqual(s.last_marker_checks[3],(0,None,"samples"))
