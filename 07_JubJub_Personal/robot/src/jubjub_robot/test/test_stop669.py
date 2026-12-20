import asyncio
import time
import unittest
from types import SimpleNamespace
from jubjub_robot.motion_stop import StopMonitor
from jubjub_robot.pick_executor import PickExecutor


class Stop669(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = StopMonitor()
        self.e = PickExecutor.__new__(PickExecutor)
        self.e.node = SimpleNamespace(manager=SimpleNamespace(), stop_monitor=self.m,
                                      motion_ready=lambda: True)
        t = time.monotonic()
        for d in (.62, .52, .42, .32, .22, .14):
            self.m.update(t-d, t-d, 0, 0, 0, 0, 0, 0)

    def sample(self, x=0, speed=0):
        t = time.monotonic()
        self.m.update(t, t, x, 0, 0, speed, 0, 0)

    async def test_gap(self):
        self.assertFalse(self.m.stopped(0, time.monotonic()))
        asyncio.get_running_loop().call_later(.005, self.sample)
        await self.e._check_arm_control()

    async def test_pause(self):
        asyncio.get_running_loop().call_later(.005, setattr, self.e.node.manager, "pause_action", "pause")
        with self.assertRaisesRegex(RuntimeError, "arm_interrupted"):
            await self.e._check_arm_control()

    async def test_drift(self):
        asyncio.get_running_loop().call_later(.005, self.sample, .012)
        with self.assertRaisesRegex(RuntimeError, "base_moved"):
            await self.e._check_arm_control()

    async def test_drive(self):
        self.m.command(time.monotonic(), .1, 0, 0)
        with self.assertRaisesRegex(RuntimeError, "base_moved"):
            await self.e._check_arm_control()

    async def test_speed(self):
        self.sample(speed=.03)
        with self.assertRaisesRegex(RuntimeError, "base_moved"):
            await self.e._check_arm_control()

    async def test_timeout(self):
        with self.assertRaisesRegex(RuntimeError, "base_moved"):
            await asyncio.wait_for(self.e._check_arm_control(), 2.5)
