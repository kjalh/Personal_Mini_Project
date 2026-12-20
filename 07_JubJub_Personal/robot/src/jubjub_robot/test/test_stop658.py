import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from jubjub_robot.bin_sorter import BinSorter
from jubjub_robot.motion_stop import StopMonitor


class SortStop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sorter = BinSorter.__new__(BinSorter)
        self.sorter._motion_fault = False
        self.manager = SimpleNamespace(shutdown_requested=False, pause_action=None,
            stop_reason=None, pause_event=asyncio.Event(), user_pause_event=asyncio.Event(),
            stop_requested=False)
        self.monitor = StopMonitor()
        self.sorter.node = SimpleNamespace(manager=self.manager, stop_monitor=self.monitor,
            motion_ready=lambda: True, motion_block_reason=lambda: None)

    async def test_window_rollover(self):
        for t in [9.36,9.47,9.58,9.69,9.8,9.91]:
            self.monitor.update(t,t,0,0,0,0,0,0)
        self.assertTrue(self.monitor.stopped(9.23,10))
        self.assertFalse(self.monitor.stopped(0,10.031))
        clock = SimpleNamespace(monotonic=lambda: 10.031)
        async def tick(delay):
            clock.monotonic = lambda: 10.081
            self.monitor.update(10.08,10.08,0,0,0,0,0,0)
        with patch('jubjub_robot.bin_sorter.time',clock), patch('jubjub_robot.bin_sorter.asyncio.sleep',tick):
            self.assertTrue(await asyncio.wait_for(self.sorter.wait_sort_ready(),.5))

    async def test_motion_blocks(self):
        self.monitor.command(time.monotonic(),.1,0,0)
        self.assertFalse(await asyncio.wait_for(self.sorter.wait_sort_ready(),.3))

    async def test_stop_interrupts(self):
        asyncio.get_running_loop().call_later(.02,self.manager.pause_event.set)
        self.assertFalse(await asyncio.wait_for(self.sorter.wait_sort_ready(),.3))

    async def test_timeout(self):
        self.assertFalse(await asyncio.wait_for(self.sorter.wait_sort_ready(),2.6))

    async def test_pose_loss(self):
        self.sorter.node.motion_ready = lambda: False
        self.sorter.node.motion_block_reason = lambda: 'pose_or_battery_unavailable'
        self.assertFalse(await asyncio.wait_for(self.sorter.wait_sort_ready(),.3))
