"""순찰 판단을 한다. WebSocket은 adapter가, 실제 움직임은 ROS 클라이언트가 맡는다."""
import asyncio
import base64
import logging
import math
import time
from enum import Enum
from uuid import uuid4

from .robot_types import (EndResult, InputsPort, JsonObject, MapTrack, NavigationResult,
                          NavigatorPort, PickPort, Pose, Waypoint, XY)
from .server_adapter import ServerAdapter

logger = logging.getLogger(__name__)

MATERIALS = ("plastic", "can", "glass", "general")   # 주울 수 있는 재질
PICK_RANGE_M = 0.25                                  # 이 거리 안이어야 집기


class RobotState(str, Enum):
    IDLE = "idle"
    PATROLLING = "patrolling"
    PICKING = "picking"
    RETURNING = "returning"
    ERROR = "error"
    EMPTYING = "emptying"


def to_server_state(state: RobotState) -> str:
    """순찰·집기 중은 서버에서 둘 다 working."""
    if state in (RobotState.PATROLLING, RobotState.PICKING):
        return "working"
    return state.value


def dist(a, b) -> float:
    return math.dist((a["x"], a["y"]), (b["x"], b["y"]))


class JubjubManager:

    def __init__(self, adapter: ServerAdapter, navigator: NavigatorPort | None = None,
                 pick_executor: PickPort | None = None, inputs: InputsPort | None = None) -> None:
        self.adapter = adapter
        self.navigator = navigator
        self.pick_executor = pick_executor
        self.inputs = inputs
        self.state = RobotState.IDLE
        self.patrol_id: int | None = None
        self.home: XY | None = None
        self.points: list[Waypoint] = []
        self.latest_tracks: list[MapTrack] = []
        self.stop_event = asyncio.Event()
        self.shutdown_requested = False
        self.tracks_updated = asyncio.Event()
        self.patrol_task: asyncio.Task[None] | None = None
        self.event_tail: asyncio.Task[None] | None = None
        self.handled_tracks: set[int] = set()
        self.active_track_id: int | None = None
        # 임시 수거 규칙 (실제 집기는 검증 전까지 꺼져 있음)
        self.max_target_distance_m = 1.0
        self.max_detour_m = 2.0
        self.detour_used_m = 0.0
        self.max_collection_attempts = 3
        self.collection_attempts = 0

    # ---- 상태 / 보고 ----

    @property
    def stop_requested(self) -> bool:
        return self.stop_event.is_set()

    def request_stop(self) -> None:
        self.stop_event.set()
        logger.info("stop_requested patrol_id=%s state=%s", self.patrol_id, self.state.value)

    def request_shutdown(self) -> None:
        self.shutdown_requested = True
        self.request_stop()

    def update_tracks(self, tracks: list[MapTrack]) -> None:
        self.latest_tracks = tracks
        self.tracks_updated.set()

    def status_data(self, position: Pose, battery_voltage: float) -> JsonObject:
        return {"state": to_server_state(self.state), "patrol_id": self.patrol_id,
                "position": position, "battery_voltage": battery_voltage}

    def queue_event(self, kind: str, data: JsonObject) -> None:
        """이벤트를 순서대로 보내되, 다음 이동은 기다리지 않게 뒤에서 보낸다."""
        previous = self.event_tail

        async def deliver() -> None:
            if previous is not None:
                await previous
            await self.adapter.send_event(kind, data)

        self.event_tail = asyncio.create_task(deliver(), name=f"event:{kind}")

    def _error_data(self, code: str, detail: str, action: str, pose: Pose) -> JsonObject:
        return {"code": code, "patrol_id": self.patrol_id, "action": action,
                "position": {"x": pose["x"], "y": pose["y"]}, "detail": detail}

    def queue_error(self, code: str, detail: str) -> None:
        pose = self.inputs.position if self.inputs is not None else None
        if pose is None:
            logger.error("Cannot report %s without a measured map pose", code)
            return
        self.queue_event("error", self._error_data(code, detail, "returning", pose))

    async def _report_error(self, code: str, detail: str, action: str = "returning") -> None:
        if self.inputs is None or self.inputs.position is None:
            raise RuntimeError("Cannot report error without a measured pose")
        await self.adapter.send_event("error", self._error_data(code, detail, action, self.inputs.position))

    def reconcile_finished_patrol(self) -> bool:
        """서버가 이미 끝낸 순찰은 로봇이 멈춰 있을 때만 받아들인다."""
        if (self.state != RobotState.ERROR or self.patrol_id is None
                or (self.navigator is not None and self.navigator.moving)):
            return False
        logger.warning("Server already finished failed patrol_id=%s", self.patrol_id)
        self._clear_patrol(RobotState.ERROR)
        return True

    def _clear_patrol(self, state: RobotState) -> None:
        self.state = state
        self.patrol_id = None
        self.home = None
        self.points = []
        self.active_track_id = None

    # ---- 서버 명령 ----

    async def command_loop(self) -> None:
        while True:
            command = await self.adapter.server_commands.get()
            try:
                await self.handle_command(command)
            except Exception:
                logger.exception("Command failed; continuing to receive commands")

    async def handle_command(self, command: JsonObject) -> None:
        """명령 하나 처리 → ACK → (시작이면) 순찰 시작."""
        is_start = command["type"] == "patrol_start"
        if is_start:
            accepted, reason = await self.accept_start(command["data"])
        elif command["type"] == "patrol_stop":
            accepted, reason = await self.accept_stop(command["data"])
        else:
            accepted, reason = False, "unsupported_command"
        try:
            await self.adapter.send_command_ack(command["message_id"], accepted, reason)
        except Exception:
            if accepted and is_start:
                self._clear_patrol(RobotState.IDLE)   # ACK 못 보냈으면 움직이지 않는다
            raise
        logger.info("command_processed type=%s message_id=%s accepted=%s reason=%s",
                    command["type"], command["message_id"], accepted, reason)
        if accepted and is_start:
            self.patrol_task = asyncio.create_task(self.run_patrol(), name=f"patrol:{self.patrol_id}")
            self.patrol_task.add_done_callback(self._patrol_done)

    def _patrol_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Patrol task failed; client remains running",
                         exc_info=(type(error), error, error.__traceback__))
            self.state = RobotState.ERROR

    async def accept_start(self, data: JsonObject) -> tuple[bool, str | None]:
        if self.shutdown_requested:
            return False, "shutting_down"
        if self.state != RobotState.IDLE:
            return False, "already_working"
        if self.navigator is None or not self.navigator.ready():
            return False, "navigation_not_ready"
        if self.inputs is None or not self.inputs.motion_ready():
            return False, "map_pose_lidar_or_battery_not_ready"
        try:
            patrol_id, home, points = data["patrol_id"], data["home"], data["points"]
            if type(patrol_id) is not int or patrol_id <= 0 or not isinstance(points, list):
                raise ValueError
            for point in [home, *points]:
                if not all(math.isfinite(float(point[key])) for key in ("x", "y")):
                    raise ValueError
            if len({point["seq"] for point in points}) != len(points):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return False, "invalid_patrol_route"
        self.patrol_id = patrol_id
        self.home = home
        self.points = sorted(points, key=lambda point: point["seq"])
        self.stop_event.clear()
        self.handled_tracks.clear()
        self.detour_used_m = 0.0
        self.collection_attempts = 0
        self.state = RobotState.PATROLLING
        logger.info("Patrol accepted: %s", patrol_id)
        return True, None

    async def accept_stop(self, data: JsonObject) -> tuple[bool, str | None]:
        if self.patrol_id is None or data.get("patrol_id") != self.patrol_id:
            return False, "no_active_patrol"
        self.request_stop()   # 순찰 task가 보고 이동을 취소한다
        return True, None

    # ---- 순찰 ----

    async def run_patrol(self) -> None:
        """점을 순서대로 돌고 도착/건너뜀을 알린 뒤 집으로 간다."""
        if self.navigator is None:
            raise RuntimeError("Navigator not configured")
        skipped = 0
        logger.info("patrol_started patrol_id=%s points=%s", self.patrol_id, len(self.points))
        try:
            for point in self.points:
                if self.stop_requested:
                    break
                logger.info("waypoint_started patrol_id=%s seq=%s goal=(%s,%s)",
                            self.patrol_id, point["seq"], point["x"], point["y"])
                result = await self._visit_point(point)
                if result == NavigationResult.FAILED and not self.stop_requested:
                    logger.warning("waypoint_retry patrol_id=%s seq=%s", self.patrol_id, point["seq"])
                    result = await self._visit_point(point)
                if self.stop_requested:
                    break
                if result == NavigationResult.CANCELED:
                    logger.error("Unexpected navigation cancellation; returning home")
                    self.queue_error("device_failure", "Unexpected navigation cancellation")
                    await self.return_home("aborted")
                    return
                arrived = {"patrol_id": self.patrol_id, "seq": point["seq"]}
                if result == NavigationResult.SUCCEEDED:
                    skipped = 0
                    self.queue_event("point_arrived", {**arrived, "result": "arrived"})
                else:
                    skipped += 1
                    self.queue_event("point_arrived", {**arrived, "result": "skipped", "reason": "navigation_failed"})
                    if skipped >= 2:
                        logger.error("Two consecutive points were skipped; returning home")
                        self.queue_error("path_blocked", "Two consecutive points were skipped")
                        await self.return_home("aborted")
                        return
            if not self.shutdown_requested:
                await self.return_home("stopped" if self.stop_requested else "completed")
        except Exception:
            logger.exception("Patrol failed")
            if (not self.shutdown_requested and self.state in (RobotState.PATROLLING, RobotState.PICKING)
                    and self.home is not None and self.navigator.ready()):
                try:
                    await self.return_home("aborted")
                    return
                except Exception:
                    logger.exception("Fallback return failed")
            self.state = RobotState.ERROR

    async def return_home(self, end_result: EndResult) -> None:
        """집으로 가서 patrol_end를 보낸다. 두 번 실패하면 error."""
        if self.shutdown_requested:
            return
        self.state = RobotState.RETURNING
        logger.info("return_started patrol_id=%s result=%s", self.patrol_id, end_result)
        if self.home is None or self.navigator is None:
            raise RuntimeError("No home point")
        for _ in range(2):
            if self.shutdown_requested:
                return
            for _ in range(60):   # 최대 30초 동안 움직일 준비를 기다린다
                if self.inputs is not None and self.inputs.motion_ready() and self.navigator.ready():
                    break
                await asyncio.sleep(0.5)
            else:
                logger.error("Return blocked: map pose, lidar, battery or Nav2 unavailable")
                await self._finish_return_failure("Map pose, lidar, battery or Nav2 unavailable")
                return
            result = await self.navigator.go_to(self.home["x"], self.home["y"])
            if self.shutdown_requested:
                return
            if result == NavigationResult.CANCELED:
                await self._finish_return_failure("Home navigation canceled")
                return
            if result == NavigationResult.SUCCEEDED:
                if self.event_tail is not None:
                    await self.event_tail
                await self.adapter.send_event("patrol_end", {"patrol_id": self.patrol_id, "result": end_result})
                self.event_tail = None
                self._clear_patrol(RobotState.IDLE)
                logger.info("Patrol ended: %s", end_result)
                return
        await self._finish_return_failure("Navigation to home failed twice")

    async def _finish_return_failure(self, detail: str) -> None:
        self.state = RobotState.ERROR
        await self._report_error("return_failed", detail, action="stopped")
        self._clear_patrol(RobotState.ERROR)

    async def _visit_point(self, point: Waypoint) -> NavigationResult:
        """점 하나로 간다. 가다가 쓰레기를 주우면 같은 점으로 다시 간다."""
        while not self.stop_requested:
            result, target = await self._move_until_target(point)
            if self.stop_requested:
                return result
            if target is None and result == NavigationResult.SUCCEEDED:
                target = self._select_target(point)   # 도착과 동시에 새 관측이 왔을 수 있음
            if target is None:
                return result
            await self._approach_and_pick(target, point)
            logger.info("waypoint_resumed patrol_id=%s seq=%s", self.patrol_id, point["seq"])
        return NavigationResult.CANCELED

    async def _cancel_move(self, move_task: asyncio.Task[NavigationResult], reason: str) -> NavigationResult:
        """Nav2 취소를 요청하고 최종 결과를 기다린다."""
        if not move_task.done():
            logger.info("move_cancel_requested patrol_id=%s reason=%s", self.patrol_id, reason)
            await self.navigator.cancel()
        return await asyncio.wait_for(asyncio.shield(move_task), timeout=10.0)

    async def _move_until_target(self, point: Waypoint, *, allow_collection: bool = True
                                 ) -> tuple[NavigationResult, MapTrack | None]:
        """이동 하나를 맡아서 '도착 / 정지 요청 / 쓰레기 발견' 중 먼저 오는 것을 기다린다."""
        if self.stop_requested:
            return NavigationResult.CANCELED, None
        move_task = asyncio.create_task(self.navigator.go_to(point["x"], point["y"]),
                                        name=f"move:{self.patrol_id}:{point['seq']}")
        stop_task = asyncio.create_task(self.stop_event.wait(), name="stop_wait")
        try:
            while True:
                tracks_task = (asyncio.create_task(self.tracks_updated.wait(), name="tracks_wait")
                               if allow_collection else None)
                try:
                    waiters: set[asyncio.Task] = {move_task, stop_task}
                    if tracks_task is not None:
                        waiters.add(tracks_task)
                    done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                    if self.stop_requested:
                        return await self._cancel_move(move_task, "patrol_stop"), None
                    if move_task in done:
                        return move_task.result(), None
                    self.tracks_updated.clear()
                    target = self._select_target(point)
                    if target is None:
                        continue
                    result = await self._cancel_move(move_task, "collection")
                    if result == NavigationResult.CANCELED and not self.stop_requested:
                        return result, target
                    return result, None
                finally:
                    if tracks_task is not None:
                        tracks_task.cancel()
                        await asyncio.gather(tracks_task, return_exceptions=True)
        finally:
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
            if not move_task.done():
                try:
                    await self._cancel_move(move_task, "owner_cleanup")
                except Exception:
                    logger.exception("navigation_stop_unconfirmed; verify physical stop")
                    move_task.cancel()
                    await asyncio.gather(move_task, return_exceptions=True)
                    raise
            else:
                await asyncio.gather(move_task, return_exceptions=True)

    # ---- 쓰레기 수거 ----

    def _valid(self, track: MapTrack, material: str | None = None) -> bool:
        """지금 보이고, 최신이고, 재질·신뢰도·좌표가 정상인 track인지."""
        return (track["observed"] and self.inputs.is_track_fresh(track["last_seen"])
                and (track["material"] in MATERIALS if material is None else track["material"] == material)
                and 0.5 <= track["confidence"] <= 1.0
                and all(math.isfinite(track[k]) for k in ("x", "y", "z")))

    def _find(self, track_id: int) -> MapTrack | None:
        return next((t for t in self.latest_tracks if t["track_id"] == track_id), None)

    def _collection_cost(self, target: MapTrack, point: Waypoint, pose: Pose) -> float:
        """쓰레기 들렀다 가면 더 가는 직선거리 (실제 경로 아님)."""
        return max(0.0, dist(pose, target) + dist(target, point) - dist(pose, point))

    def _select_target(self, point: Waypoint) -> MapTrack | None:
        """가깝고 덜 돌아가는, 아직 안 다룬 쓰레기 하나를 고른다."""
        inputs = self.inputs
        if (self.stop_requested or self.pick_executor is None
                or not self.pick_executor.ready() or inputs is None
                or not inputs.ready() or inputs.position is None or inputs.jpeg is None
                or time.monotonic() - inputs.jpeg_received_at > 5
                or time.monotonic() - inputs.tracks_received_at > 5
                or self.collection_attempts >= self.max_collection_attempts):
            return None
        pose = inputs.position
        candidates: list[tuple[float, float, MapTrack]] = []
        for track in self.latest_tracks:
            if track["track_id"] in self.handled_tracks or not self._valid(track):
                continue
            distance = dist(pose, track)
            cost = self._collection_cost(track, point, pose)
            if distance <= self.max_target_distance_m and self.detour_used_m + cost <= self.max_detour_m:
                candidates.append((cost, distance, track))
        if not candidates:
            return None
        cost, distance, track = min(candidates, key=lambda item: (item[0], item[1], item[2]["track_id"]))
        logger.info("target_selected patrol_id=%s seq=%s track_id=%s distance=%.3f detour=%.3f",
                    self.patrol_id, point["seq"], track["track_id"], distance, cost)
        return track

    async def _approach_and_pick(self, target: MapTrack, point: Waypoint) -> None:
        """다시 확인 → 20cm 앞까지 다가감 → 두 번 더 보이면 집기.
        실제 집기는 다가가기·팔 동작이 검증될 때까지 꺼져 있다."""
        inputs = self.inputs
        if (self.stop_requested or inputs is None or self.pick_executor is None
                or not self.pick_executor.ready() or not inputs.ready() or inputs.position is None):
            return
        track_id = target["track_id"]
        current = self._find(track_id)
        self.handled_tracks.add(track_id)
        self.collection_attempts += 1
        if current is None or not self._valid(current, target["material"]):
            logger.info("target_lost track_id=%s", track_id)
            return
        pose = inputs.position
        cost = self._collection_cost(current, point, pose)
        distance = dist(pose, current)
        if distance > self.max_target_distance_m or self.detour_used_m + cost > self.max_detour_m:
            return
        self.detour_used_m += cost
        self.active_track_id = track_id
        try:
            if distance > PICK_RANGE_M:
                # 임시 정지 거리. 집기 켜기 전에 로봇 크기·팔 길이 확인 필요.
                scale = (distance - 0.20) / distance
                approach: Waypoint = {
                    "seq": point["seq"],
                    "x": pose["x"] + (current["x"] - pose["x"]) * scale,
                    "y": pose["y"] + (current["y"] - pose["y"]) * scale,
                }
                logger.info("approach_started patrol_id=%s track_id=%s goal=(%.3f,%.3f)",
                            self.patrol_id, track_id, approach["x"], approach["y"])
                result, _ = await self._move_until_target(approach, allow_collection=False)
                if result == NavigationResult.CANCELED and not self.stop_requested:
                    raise RuntimeError("Approach unexpectedly canceled")
                if result != NavigationResult.SUCCEEDED or self.stop_requested:
                    logger.warning("approach_ended track_id=%s result=%s", track_id, result.value)
                    return
            confirmed = await self._confirm_track(current)
            if confirmed is None or self.stop_requested:
                logger.info("target_confirmation_failed track_id=%s", track_id)
                return
            await self.handle_detection(confirmed)
        finally:
            self.active_track_id = None

    async def _confirm_track(self, initial: MapTrack) -> MapTrack | None:
        """멈춘 상태에서 3초 안에 같은 쓰레기가 새로 2번 더 보이면 확정 (인식 확인일 뿐)."""
        if self.inputs is None:
            return None
        seen = (initial["last_seen"]["sec"], initial["last_seen"]["nanosec"])
        count = 0
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not self.stop_requested:
            if self.inputs.ready() and self.inputs.position is not None:
                pose = self.inputs.position
                for track in self.latest_tracks:
                    if (track["track_id"] != initial["track_id"] or not self._valid(track, initial["material"])
                            or dist(track, pose) > PICK_RANGE_M):
                        continue
                    stamp = (track["last_seen"]["sec"], track["last_seen"]["nanosec"])
                    if stamp > seen:
                        seen = stamp
                        count += 1
                        if count >= 2:
                            return track
            await asyncio.sleep(0.05)
        return None

    async def handle_detection(self, detection: MapTrack) -> None:
        """detection을 서버에 먼저 저장하고, 그다음 집기를 시도해 결과를 보낸다."""
        if self.inputs is None or self.pick_executor is None or self.inputs.jpeg is None:
            return
        detection_id = str(uuid4())
        logger.info("detection_started patrol_id=%s track_id=%s detection_id=%s",
                    self.patrol_id, detection["track_id"], detection_id)
        await self.adapter.send_event("detection", {
            "detection_id": detection_id,
            "patrol_id": self.patrol_id,
            "material": detection["material"],
            "confidence": detection["confidence"],
            "position": {"x": detection["x"], "y": detection["y"]},
            "image": base64.b64encode(self.inputs.jpeg).decode("ascii"),
        })
        self.state = RobotState.PICKING
        logger.info("pick_started patrol_id=%s track_id=%s detection_id=%s",
                    self.patrol_id, detection["track_id"], detection_id)
        try:
            # 서버 ACK에 몇 초 걸렸을 수 있으니 다시 확인
            current = self._find(detection["track_id"])
            if (self.stop_requested or current is None
                    or not self.inputs.ready() or self.inputs.position is None
                    or not self.pick_executor.ready()
                    or not self._valid(current, detection["material"])
                    or dist(current, self.inputs.position) > PICK_RANGE_M):
                success, reason = False, "target_not_ready"
            else:
                success, reason = await self.pick_executor.pick(current)
            result = {"detection_id": detection_id, "patrol_id": self.patrol_id,
                      "result": "collected" if success else "failed"}
            if not success:
                result["reason"] = (reason or "pick_failed")[:1000]
            await self.adapter.send_event("pick_result", result)
            logger.info("pick_finished patrol_id=%s track_id=%s detection_id=%s success=%s reason=%s",
                        self.patrol_id, detection["track_id"], detection_id, success, reason)
        finally:
            self.state = RobotState.PATROLLING
