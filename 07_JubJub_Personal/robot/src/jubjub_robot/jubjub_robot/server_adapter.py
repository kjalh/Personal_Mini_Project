"""Receive server commands and build WebSocket replies."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import TYPE_CHECKING, Callable

from .robot_types import DebugFrame, EventKind, JsonObject

if TYPE_CHECKING:
    from websockets.asyncio.client import ClientConnection
from datetime import datetime, timezone
from uuid import UUID, uuid4

HELLO_ACK_TIMEOUT_SECONDS = 10
EVENT_ACK_TIMEOUT_SECONDS = 10
SERVER_COMMANDS = (
    "patrol_start",
    "patrol_stop",
    "patrol_resume",
    "patrol_return",
    "pose_reset",
)
logger = logging.getLogger(__name__)


class ServerRejected(ValueError):
    pass


class TaskAlreadyFinished(ServerRejected):
    pass


class ServerAdapter:
    """Own one WebSocket connection and translate robot events into server messages."""

    def __init__(self, server_url: str, robot_id: int, token: str):
        """Keep connection settings and the queue read by JubjubManager."""
        self.server_url = server_url
        self.robot_id = robot_id
        self.token = token
        self.websocket: ClientConnection | None = None
        self.server_commands: asyncio.Queue[JsonObject] = asyncio.Queue()
        self.pending_events: dict[str, asyncio.Future[JsonObject]] = {}
        self.unacknowledged_events: set[str] = set()
        self.connected = asyncio.Event()
        self.ready = False

    async def run(
        self, hello_data: Callable[[], JsonObject],
        on_task_finished: Callable[[], bool] | None = None,
    ) -> None:
        """Reconnect after transport failures while the robot process stays alive."""
        from websockets.asyncio.client import connect

        headers = {
            "X-Robot-Id": str(self.robot_id),
            "Authorization": f"Bearer {self.token}",
        }
        while True:
            try:
                async with connect(self.server_url, additional_headers=headers) as websocket:
                    self.websocket = websocket
                    await self.send_hello(hello_data())
                    self.ready = True
                    self.connected.set()
                    logger.info("WebSocket hello acknowledged; ready")
                    await self.receive_loop()
            except TaskAlreadyFinished:
                if on_task_finished is None or not on_task_finished():
                    logger.error("Server finished a patrol that may still be moving; keeping local state")
            except Exception:
                logger.exception("WebSocket session failed; reconnecting")
            finally:
                self.ready = False
                self.connected.clear()
                self.websocket = None
                for future in self.pending_events.values():
                    if not future.done():
                        future.set_exception(ConnectionError("WebSocket disconnected"))
                self.pending_events.clear()
                logger.info("WebSocket session closed")
            await asyncio.sleep(3.0)

    async def send_hello(self, data: JsonObject) -> None:
        """Send current robot state and wait for the matching server ACK."""
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")

        hello_id = str(uuid4())
        await self.websocket.send(
            json.dumps(
                {
                    "type": "hello",
                    "message_id": hello_id,
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "data": data,
                }
            )
        )
        early_commands: list[JsonObject] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + HELLO_ACK_TIMEOUT_SECONDS
        while True:
            response = json.loads(
                await asyncio.wait_for(self.websocket.recv(), max(0.0, deadline - loop.time()))
            )
            if not isinstance(response, dict):
                raise TypeError("Server message must be a JSON object")
            if response.get("type") == "ack" and response.get("request_id") == hello_id:
                if response.get("data") != {"result": "ok"}:
                    raise ValueError("Server rejected hello")
                for command in early_commands:
                    await self._queue_command(command)
                return
            if response.get("type") in SERVER_COMMANDS:
                if len(early_commands) >= 100:
                    raise ValueError("Too many commands before hello ACK")
                early_commands.append(response)
            elif response.get("code") == "robot_task_finished":
                raise TaskAlreadyFinished("Server already finished the local patrol")
            else:
                raise ValueError(
                    f"Unexpected response to hello: {response.get('code', response.get('type'))}"
                )

    async def _queue_command(self, message: JsonObject) -> None:
        """Validate the command envelope before handing it to the manager."""
        command_id = message.get("message_id")
        if not isinstance(command_id, str) or not isinstance(message.get("data"), dict):
            raise TypeError("Invalid server command")
        UUID(command_id)
        await self.server_commands.put(message)
        logger.info("command_received type=%s message_id=%s", message.get("type"), command_id)

    async def receive_loop(self) -> None:
        """Read every post-hello WebSocket message from this single reader."""
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")

        async for raw in self.websocket:
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise TypeError("Server message must be a JSON object")
            # 서버 명령: patrol_start / patrol_stop / patrol_resume / patrol_return / pose_reset
            if message.get("type") in SERVER_COMMANDS:
                await self._queue_command(message)

            elif message.get("type") == "ack":
                request_id = message.get("request_id")
                data = message.get("data")
                if not isinstance(request_id, str) or not isinstance(data, dict):
                    raise ValueError("Invalid ACK envelope")
                future = self.pending_events.get(request_id)
                if future is not None and not future.done():
                    future.set_result(data)
            elif "status" in message and "code" in message:
                logger.warning("Server rejected message code=%s detail=%s", message.get("code"), message.get("message"))
                error = ServerRejected(f"Server rejected message: {message['code']}")
                for future in self.pending_events.values():
                    if not future.done():
                        future.set_exception(error)
            else:
                logger.warning("Ignoring unexpected server message type=%s", message.get("type"))

    async def send_command_ack(
        self, command_id: str, accepted: bool, reason: str | None = None
    ) -> None:
        """Tell the server whether the manager accepted a start or stop command."""
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        await self.websocket.send(json.dumps(make_ack(command_id, accepted, reason)))

    async def send_status(self, data: JsonObject) -> None:
        await self._send_telemetry("status", data)

    async def send_recovery_heartbeat(self) -> None:
        await self._send_telemetry("recovery_heartbeat", {})

    async def send_path(self, kind: str, patrol_id: int, points: list[tuple[float, float]]) -> None:
        if kind not in ("patrol_route", "patrol_trail"):
            raise ValueError(f"Unknown patrol path: {kind}")
        await self._send_telemetry(kind, {"patrol_id": patrol_id,
                                         "points": [{"x": x, "y": y} for x, y in points]})

    async def _send_telemetry(self, kind: str, data: JsonObject) -> None:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        await self.websocket.send(
            json.dumps(
                {
                    "type": kind,
                    "message_id": str(uuid4()),
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "data": data,
                }, allow_nan=False
            )
        )

    async def send_event(self, kind: EventKind, data: JsonObject) -> None:
        """Send a robot event and wait for the server to store and ACK it."""
        if kind not in (
            "point_arrived",
            "patrol_end",
            "detection",
            "pick_result",
            "error",
        ):
            raise ValueError(f"Unsupported robot event: {kind}")
        message_id = str(uuid4())
        message = {
            "type": kind,
            "message_id": message_id,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }
        encoded = json.dumps(message, allow_nan=False)
        self.unacknowledged_events.add(message_id)
        logger.info("event_started type=%s message_id=%s patrol_id=%s", kind, message_id, data.get("patrol_id"))
        try:
            while True:
                await self.connected.wait()
                websocket = self.websocket
                if websocket is None:
                    continue
                future: asyncio.Future[JsonObject] = asyncio.get_running_loop().create_future()
                self.pending_events[message_id] = future
                try:
                    for attempt in range(2):
                        # Keep the same ID when an ACK is lost; the server deduplicates receipts.
                        await websocket.send(encoded)
                        try:
                            response = await asyncio.wait_for(asyncio.shield(future), EVENT_ACK_TIMEOUT_SECONDS)
                            if response != {"result": "ok"}:
                                raise ServerRejected(f"Server rejected {kind}: {response}")
                            logger.info("event_acknowledged type=%s message_id=%s", kind, message_id)
                            return
                        except asyncio.TimeoutError:
                            logger.warning("event_ack_timeout type=%s message_id=%s attempt=%s", kind, message_id, attempt + 1)
                except ServerRejected:
                    raise
                except Exception:
                    logger.exception("Event delivery interrupted; retrying type=%s message_id=%s", kind, message_id)
                finally:
                    self.pending_events.pop(message_id, None)
                    if not future.done():
                        future.cancel()
                    elif not future.cancelled():
                        future.exception()
                await asyncio.sleep(1.0)
        finally:
            self.unacknowledged_events.discard(message_id)

    async def send_debug_frame(
        self,
        frame: DebugFrame,
        active_track_id: int | None = None,
        *,
        extra: JsonObject | None = None,
    ) -> None:
        """Best-effort debug telemetry. Only enable against a compatible server."""
        if not self.ready or self.websocket is None:
            raise ConnectionError("WebSocket hello is not complete")
        if len(frame["jpeg"]) > 1_000_000:
            raise ValueError("Debug JPEG exceeds the 1 MB draft limit")
        data: JsonObject = {
            **{key: value for key, value in frame.items() if key != "jpeg"},
            "jpeg": base64.b64encode(frame["jpeg"]).decode("ascii"),
            "active_track_id": active_track_id,
        }
        if extra:
            data.update(extra)
        await self.websocket.send(json.dumps({
            "type": "debug_frame",
            "message_id": str(uuid4()),
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }, allow_nan=False))


def make_ack(command_id: str, accepted: bool, reason: str | None = None) -> JsonObject:
    """Build an ACK whose request_id names the server command message_id."""
    UUID(command_id)
    data = {"result": "accepted" if accepted else "rejected"}
    if reason is not None:
        data["reason"] = reason
    return {
        "type": "ack",
        "message_id": str(uuid4()),
        "request_id": command_id,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
