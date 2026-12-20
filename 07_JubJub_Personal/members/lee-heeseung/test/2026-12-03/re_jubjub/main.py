"""줍줍 로봇 클라이언트 시작점. ROS와 서버 연결, 순찰 관리자를 한 asyncio 루프에서 돌린다."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING

from .jubjub_manager import JubjubManager, RobotState
from .server_adapter import ServerAdapter

if TYPE_CHECKING:
    from .robot_inputs import RobotInputs

logger = logging.getLogger(__name__)


async def spin_ros(node: RobotInputs) -> None:
    import rclpy
    while rclpy.ok():
        rclpy.spin_once(node, timeout_sec=0.01)
        await asyncio.sleep(0)


async def status_loop(adapter: ServerAdapter, manager: JubjubManager, inputs: RobotInputs) -> None:
    """2초마다 상태 보고."""
    while True:
        if adapter.ready and inputs.ready():
            try:
                await adapter.send_status(manager.status_data(inputs.position, inputs.battery_voltage))
            except Exception:
                logger.exception("Status send failed; waiting for reconnect")
        await asyncio.sleep(2.0)


async def motion_safety_loop(manager: JubjubManager, navigator, inputs: RobotInputs) -> None:
    """움직이는 중 라이다·배터리에 문제가 생기면 멈춘다."""
    while True:
        if navigator.moving and not inputs.motion_ready():
            manager.request_stop()
            try:
                await navigator.cancel()
                await asyncio.wait_for(navigator.wait_idle(), timeout=10.0)
            except Exception:
                logger.exception("Motion stop unconfirmed after lidar or battery fault")
        await asyncio.sleep(0.2)


async def debug_loop(adapter: ServerAdapter, manager: JubjubManager, inputs: RobotInputs) -> None:
    """새 디버그 화면이 오면 (같은 시각 것은 한 번만) 서버로 보낸다."""
    last_stamp: tuple[int, int] | None = None
    while True:
        await inputs.debug_updated.wait()
        inputs.debug_updated.clear()
        frame = inputs.get_debug_frame() if adapter.ready else None
        if frame is None:
            continue
        stamp = (frame["stamp"]["sec"], frame["stamp"]["nanosec"])
        if stamp == last_stamp:
            continue
        try:
            await adapter.send_debug_frame(frame, active_track_id=manager.active_track_id)
        except Exception:
            logger.exception("Debug frame send failed")
        last_stamp = stamp


async def main(debug: bool = False, use_sim_time: bool = False) -> None:
    import rclpy
    from rclpy.parameter import Parameter
    from .navigator import Navigator
    from .pick_executor import PickExecutor
    from .robot_inputs import RobotInputs

    adapter = ServerAdapter(os.environ["ROBOT_SERVER_URL"], int(os.environ["ROBOT_ID"]), os.environ["ROBOT_TOKEN"])
    manager = JubjubManager(adapter)
    if os.environ.get("ROBOT_RECOVERY_REQUIRED") == "1":
        manager.state = RobotState.ERROR
        logger.warning("Recovery required; refusing new patrols until the flag is cleared")

    rclpy.init(args=[])
    inputs = None
    navigator = None
    tasks: list[asyncio.Task[None]] = []

    def start(coro, name: str) -> asyncio.Task[None]:
        task = asyncio.create_task(coro, name=name)
        tasks.append(task)
        return task

    try:
        inputs = RobotInputs(manager, debug=debug)
        if use_sim_time:
            inputs.set_parameters([Parameter("use_sim_time", value=True)])
        navigator = Navigator(inputs)
        pick_executor = PickExecutor()
        if not pick_executor.ready():
            logger.warning("Physical pick disabled: actuator contract not verified; patrol only")
        manager.inputs = inputs
        manager.navigator = navigator
        manager.pick_executor = pick_executor

        ros_task = start(spin_ros(inputs), "spin_ros")

        # bringup이 첫 센서 값을 줄 때까지 기다린다
        while not inputs.ready():
            if ros_task.done():
                ros_task.result()
                raise RuntimeError("ROS spin stopped before robot inputs became ready")
            await asyncio.sleep(0.5)

        def hello_data() -> dict:
            if not inputs.ready():
                raise RuntimeError("Robot observations are not ready for hello")
            return {**manager.status_data(inputs.position, inputs.battery_voltage),
                    "pending_count": len(adapter.unacknowledged_events)}

        start(status_loop(adapter, manager, inputs), "status_loop")
        start(manager.command_loop(), "command_loop")
        start(motion_safety_loop(manager, navigator, inputs), "motion_safety")
        if debug:
            start(debug_loop(adapter, manager, inputs), "debug_loop")
        start(adapter.run(hello_data, manager.reconcile_finished_patrol), "server_adapter")

        # 하나라도 끝나면(=예상 못한 종료) 에러를 올린다
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()

    finally:
        manager.request_shutdown()

        # 새 명령은 그만 받되, 이동 정리가 끝날 때까지 ROS는 계속 돌린다
        command_tasks = [task for task in tasks if task.get_name() == "command_loop"]
        for task in command_tasks:
            task.cancel()
        await asyncio.gather(*command_tasks, return_exceptions=True)

        patrol_task = manager.patrol_task
        try:
            if navigator is not None:
                await asyncio.wait_for(navigator.cancel(), timeout=6.0)
                await asyncio.wait_for(navigator.wait_idle(), timeout=10.0)
            if patrol_task is not None and not patrol_task.done():
                await asyncio.wait_for(asyncio.shield(patrol_task), timeout=15.0)
        except Exception:
            logger.exception("Shutdown outcome unconfirmed; verify physical stop")

        if patrol_task is not None:
            tasks.append(patrol_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

        if inputs is not None:
            inputs.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


class TaskNameFilter(logging.Filter):
    """로그에 지금 돌고 있는 asyncio task 이름을 붙인다."""
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        record.task_name = task.get_name() if task is not None else "-"
        return True


def configure_logging(log_path: Path, level: str = "INFO") -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handlers = [logging.StreamHandler(),
                RotatingFileHandler(log_path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")]
    for handler in handlers:
        handler.addFilter(TaskNameFilter())
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] pid=%(process)d [%(task_name)s] "
               "%(name)s.%(funcName)s:%(lineno)d | %(message)s",
        handlers=handlers,
    )
    # websockets 디버그 로그에는 토큰·이미지가 찍힐 수 있다
    logging.getLogger("websockets").setLevel(logging.WARNING)


def cli() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--use-sim-time", action="store_true")
    parser.add_argument("--log-file", type=Path, default=Path.home() / "jubjub_client" / "logs" / "jubjub.log")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    args = parser.parse_args()
    configure_logging(args.log_file, args.log_level)
    asyncio.run(main(debug=args.debug, use_sim_time=args.use_sim_time))


if __name__ == "__main__":
    cli()
