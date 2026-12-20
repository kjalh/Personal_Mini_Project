import asyncio
import sys
import types
import unittest
from unittest.mock import patch

from jubjub_robot.server_adapter import ServerAdapter, TaskAlreadyFinished


class ReconnectTest(unittest.IsolatedAsyncioTestCase):
    async def test_finished_task_reconciles_before_next_hello(self):
        hello_values = []
        reconciled = []
        reconnected = asyncio.Event()
        adapter = ServerAdapter("ws://unused", 26, "test-token")

        class Connection:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *_):
                return False

        async def send_hello(data):
            hello_values.append(data)
            if len(hello_values) == 1:
                raise TaskAlreadyFinished("already ended")

        async def receive_loop():
            reconnected.set()
            await asyncio.Event().wait()

        def reconcile():
            reconciled.append(True)
            return True

        adapter.send_hello = send_hello
        adapter.receive_loop = receive_loop
        client = types.ModuleType("websockets.asyncio.client")
        client.connect = lambda *_args, **_kwargs: Connection()
        modules = {
            "websockets": types.ModuleType("websockets"),
            "websockets.asyncio": types.ModuleType("websockets.asyncio"),
            "websockets.asyncio.client": client,
        }
        with patch.dict(sys.modules, modules):
            task = asyncio.create_task(adapter.run(
                lambda: {"patrol_id": None if reconciled else 55}, reconcile
            ))
            try:
                await asyncio.wait_for(reconnected.wait(), 4)
                self.assertEqual(hello_values, [{"patrol_id": 55}, {"patrol_id": None}])
                self.assertEqual(len(reconciled), 1)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_hello_reports_finished_task(self):
        adapter = ServerAdapter("ws://unused", 26, "test-token")

        class Socket:
            async def send(self, _raw):
                pass

            async def recv(self):
                return '{"status":409,"code":"robot_task_finished"}'

        adapter.websocket = Socket()
        with self.assertRaises(TaskAlreadyFinished):
            await adapter.send_hello({"state": "error", "patrol_id": 55})

    async def test_disconnect_reconnects_with_current_hello(self):
        attempts = []
        hello_values = []
        reconnected = asyncio.Event()
        adapter = ServerAdapter("ws://unused", 1, "test-token")

        class Connection:
            async def __aenter__(self):
                attempts.append(True)
                return object()

            async def __aexit__(self, *_):
                return False

        async def send_hello(data):
            hello_values.append(data)

        async def receive_loop():
            if len(hello_values) == 1:
                raise ConnectionError("server stopped")
            reconnected.set()
            await asyncio.Event().wait()

        adapter.send_hello = send_hello
        adapter.receive_loop = receive_loop
        client = types.ModuleType("websockets.asyncio.client")
        client.connect = lambda *_args, **_kwargs: Connection()
        modules = {
            "websockets": types.ModuleType("websockets"),
            "websockets.asyncio": types.ModuleType("websockets.asyncio"),
            "websockets.asyncio.client": client,
        }
        with patch.dict(sys.modules, modules):
            task = asyncio.create_task(adapter.run(lambda: {"count": len(hello_values)}))
            try:
                await asyncio.wait_for(reconnected.wait(), 4)
                self.assertEqual(hello_values, [{"count": 0}, {"count": 1}])
                self.assertEqual(len(attempts), 2)
                self.assertTrue(adapter.ready)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(adapter.ready)
