"""서버와 WebSocket 하나로 주고받는다. 명령은 큐에 넣고, 이벤트는 ACK 받을 때까지 보낸다."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Callable, get_args
from uuid import UUID, uuid4

from .robot_types import DebugFrame, EventKind, JsonObject

if TYPE_CHECKING:
    from websockets.asyncio.client import ClientConnection

HELLO_ACK_TIMEOUT_SECONDS = 10
EVENT_ACK_TIMEOUT_SECONDS = 10
COMMANDS = ("patrol_start", "patrol_stop")
logger = logging.getLogger(__name__)


class ServerRejected(ValueError):
    pass


class TaskAlreadyFinished(ServerRejected):
    pass


def envelope(kind: str, data: JsonObject, message_id: str | None = None, **extra) -> JsonObject:
    """서버 메시지 공통 모양: type, message_id, (request_id), occurred_at, data."""
    return {
        "type": kind,
        "message_id": message_id or str(uuid4()),
        **extra,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }


def make_ack(command_id: str, accepted: bool, reason: str | None = None) -> JsonObject:
    """서버 명령에 대한 ACK. request_id = 명령의 message_id."""
    UUID(command_id)
    data = {"result": "accepted" if accepted else "rejected"}
    if reason is not None:
        data["reason"] = reason
    return envelope("ack", data, request_id=command_id)


class ServerAdapter:

    def __init__(self, server_url: str, robot_id: int, token: str):
        self.server_url = server_url
        self.robot_id = robot_id
        self.token = token
        self.websocket: ClientConnection | None = None
        self.server_commands: asyncio.Queue[JsonObject] = asyncio.Queue()   # JubjubManager가 읽음
        self.pending_events: dict[str, asyncio.Future[JsonObject]] = {}
        self.unacknowledged_events: set[str] = set()
        self.connected = asyncio.Event()
        self.ready = False

    def _ws(self) -> ClientConnection:
        if self.websocket is None:
            raise RuntimeError("WebSocket is not connected")
        return self.websocket

    def _fail_pending(self, error: Exception) -> None:
        for future in self.pending_events.values():
            if not future.done():
                future.set_exception(error)

    async def run(self, hello_data: Callable[[], JsonObject],
                  on_task_finished: Callable[[], bool] | None = None) -> None:
        """연결이 끊겨도 3초 뒤 다시 붙는다."""
        from websockets.asyncio.client import connect

        headers = {"X-Robot-Id": str(self.robot_id), "Authorization": f"Bearer {self.token}"}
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
                self._fail_pending(ConnectionError("WebSocket disconnected"))
                self.pending_events.clear()
                logger.info("WebSocket session closed")
            await asyncio.sleep(3.0)

    async def send_hello(self, data: JsonObject) -> None:
        """현재 상태를 보내고, 맞는 ACK가 올 때까지 기다린다. 그 사이 온 명령은 모아 뒀다 넣는다."""
        websocket = self._ws()
        hello_id = str(uuid4())
        await websocket.send(json.dumps(envelope("hello", data, hello_id)))
        early_commands: list[JsonObject] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + HELLO_ACK_TIMEOUT_SECONDS
        while True:
            response = json.loads(await asyncio.wait_for(websocket.recv(), max(0.0, deadline - loop.time())))
            if not isinstance(response, dict):
                raise TypeError("Server message must be a JSON object")
            if response.get("type") == "ack" and response.get("request_id") == hello_id:
                if response.get("data") != {"result": "ok"}:
                    raise ValueError("Server rejected hello")
                for command in early_commands:
                    await self._queue_command(command)
                return
            if response.get("type") in COMMANDS:
                if len(early_commands) >= 100:
                    raise ValueError("Too many commands before hello ACK")
                early_commands.append(response)
            elif response.get("code") == "robot_task_finished":
                raise TaskAlreadyFinished("Server already finished the local patrol")
            else:
                raise ValueError(f"Unexpected response to hello: {response.get('code', response.get('type'))}")

    async def _queue_command(self, message: JsonObject) -> None:
        command_id = message.get("message_id")
        if not isinstance(command_id, str) or not isinstance(message.get("data"), dict):
            raise TypeError("Invalid server command")
        UUID(command_id)
        await self.server_commands.put(message)
        logger.info("command_received type=%s message_id=%s", message.get("type"), command_id)

    async def receive_loop(self) -> None:
        """hello 이후의 모든 메시지를 여기 한 곳에서만 읽는다."""
        async for raw in self._ws():
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise TypeError("Server message must be a JSON object")
            if message.get("type") in COMMANDS:          # 서버에서 오는 2가지 요청
                await self._queue_command(message)
            elif message.get("type") == "ack":
                request_id, data = message.get("request_id"), message.get("data")
                if not isinstance(request_id, str) or not isinstance(data, dict):
                    raise ValueError("Invalid ACK envelope")
                future = self.pending_events.get(request_id)
                if future is not None and not future.done():
                    future.set_result(data)
            elif "status" in message and "code" in message:
                self._fail_pending(ServerRejected(f"Server rejected message: {message['code']}"))
            else:
                logger.warning("Ignoring unexpected server message type=%s", message.get("type"))

    async def send_command_ack(self, command_id: str, accepted: bool, reason: str | None = None) -> None:
        await self._ws().send(json.dumps(make_ack(command_id, accepted, reason)))

    async def send_status(self, data: JsonObject) -> None:
        """주기 상태 보고. 서버는 ACK 안 함."""
        await self._ws().send(json.dumps(envelope("status", data)))

    async def send_event(self, kind: EventKind, data: JsonObject) -> None:
        """이벤트를 보내고 서버가 저장했다는 ACK가 올 때까지 (재연결해서라도) 다시 보낸다."""
        if kind not in get_args(EventKind):
            raise ValueError(f"Unsupported robot event: {kind}")
        message_id = str(uuid4())
        encoded = json.dumps(envelope(kind, data, message_id), allow_nan=False)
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
                        # ACK를 잃어도 같은 ID로 다시 보낸다. 서버가 중복을 걸러 준다.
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

    async def send_debug_frame(self, frame: DebugFrame, active_track_id: int | None = None) -> None:
        """디버그 화면 전송 (실패해도 괜찮음)."""
        if not self.ready or self.websocket is None:
            raise ConnectionError("WebSocket hello is not complete")
        if len(frame["jpeg"]) > 1_000_000:
            raise ValueError("Debug JPEG exceeds the 1 MB draft limit")
        data: JsonObject = {
            **{key: value for key, value in frame.items() if key != "jpeg"},
            "jpeg": base64.b64encode(frame["jpeg"]).decode("ascii"),
            "active_track_id": active_track_id,
        }
        await self.websocket.send(json.dumps(envelope("debug_frame", data), allow_nan=False))
