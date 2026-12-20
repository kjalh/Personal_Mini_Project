from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time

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
    last_servo_check_at = float("-inf")
    sent_plan = None
    while True:
        if manager.pick_executor is not None and time.monotonic() - last_servo_check_at >= 5.0:
            last_servo_check_at = time.monotonic()
            try:
                await manager.pick_executor.verify_servos()
            except Exception:
                logger.exception("Servo feedback check failed")

        if (adapter.ready and inputs.ready()
            and inputs.position is not None and inputs.battery_voltage is not None):

            data = manager.status_data(
                inputs.position,
                inputs.battery_voltage,
            )

            try:
                await adapter.send_status(data)
                plan = inputs.latest_plan
                if plan is not None and plan[0] == manager.patrol_id:
                    version = (adapter.websocket, plan)
                    if version != sent_plan:
                        await adapter.send_path("patrol_route", *plan)
                        sent_plan = version
                if manager.patrol_id is not None and manager.state in (
                    RobotState.PATROLLING,
                    RobotState.PICKING,
                    RobotState.RETURNING,
                ):
                    record_trail = getattr(inputs, "record_trail", None)
                    trail = record_trail(manager.patrol_id) if callable(record_trail) else None
                    if trail:
                        await adapter.send_path("patrol_trail", manager.patrol_id, trail)
            except Exception:
                logger.exception("Status send failed; waiting for reconnect")

        await asyncio.sleep(2.0)


async def recovery_heartbeat_loop(adapter: ServerAdapter, manager: JubjubManager) -> None:
    while True:
        now = time.monotonic()
        sorter = getattr(manager, "bin_sorter", None)
        sorting_recovery = now < getattr(sorter, "_recovery_deadline", 0.)
        driving_recovery = (manager.pause_event.is_set()
                            and (now < manager.pause_deadline or manager.state == RobotState.ERROR))
        if adapter.ready and (driving_recovery or sorting_recovery):
            try:
                await adapter.send_recovery_heartbeat()
            except Exception:
                logger.exception("Recovery heartbeat send failed")
        await asyncio.sleep(2.0)


async def motion_safety_loop(manager: JubjubManager, navigator, inputs: RobotInputs) -> None:
    while True:
        if navigator.moving or manager.patrol_id is not None:
            manager.check_motion(inputs.motion_block_reason(), driving=navigator.moving)
        await asyncio.sleep(0.2)


async def send_latest_debug_frame(
    adapter: ServerAdapter, manager: JubjubManager, inputs: RobotInputs,
    last_stamp: tuple[int, int] | None,
) -> tuple[int, int] | None:

    if not adapter.ready:
        return last_stamp

    frame = inputs.get_debug_frame()

    if frame is None:
        return last_stamp

    stamp = (
        frame["stamp"]["sec"],
        frame["stamp"]["nanosec"],
    )

    if stamp == last_stamp:
        return last_stamp

    extra: dict | None = None
    if hasattr(manager, "debug_status"):
        extra = manager.debug_status()
    image_size = getattr(manager, "image_size", None)
    if image_size is not None:
        frame = {**frame, "image_width": int(image_size[0]), "image_height": int(image_size[1])}

    try:
        await adapter.send_debug_frame(
            frame,
            active_track_id=getattr(
                manager, "active_track_id", None
            ),
            extra=extra,
        )

    except Exception:
        logger.exception("Debug frame send failed")

    return stamp


async def debug_loop(adapter: ServerAdapter, manager: JubjubManager, inputs: RobotInputs) -> None:

    last_stamp: tuple[int, int] | None = None

    while True:
        await inputs.debug_updated.wait()
        inputs.debug_updated.clear()
        last_stamp = await send_latest_debug_frame(adapter, manager, inputs, last_stamp)


async def main(debug: bool = False, use_sim_time: bool = False) -> None:
    import rclpy
    from rclpy.parameter import Parameter
    from .bin_sorter import BinSorter
    from .navigator import Navigator
    from .pick_executor import PickExecutor
    from .robot_inputs import RobotInputs

    adapter = ServerAdapter(
        os.environ["ROBOT_SERVER_URL"],
        int(os.environ["ROBOT_ID"]),
        os.environ["ROBOT_TOKEN"],
    )

    manager = JubjubManager(adapter)
    if os.environ.get("ROBOT_RECOVERY_REQUIRED") == "1":
        manager.state = RobotState.ERROR
        logger.warning("Recovery required; refusing new patrols until the flag is cleared")

    rclpy.init(args=[])

    inputs = None
    navigator = None
    tasks: list[asyncio.Task[None]] = []

    try:
        inputs = RobotInputs(manager, debug=debug)
        if use_sim_time:
            inputs.set_parameters([Parameter("use_sim_time", value=True)])
        navigator = Navigator(inputs)
        pick_executor = PickExecutor(inputs)
        if not pick_executor.ready():
            logger.info("Waiting for initial servo feedback before physical pick")

        manager.inputs = inputs
        manager.navigator = navigator
        manager.pick_executor = pick_executor
        if os.environ.get("JUBJUB_ENABLE_BIN_SORTER", "1") != "0":
            manager.bin_sorter = BinSorter(inputs)

        tasks.append(
            asyncio.create_task(spin_ros(inputs), name="spin_ros")
        )

        # Keep the process alive while bringup supplies its first observations.
        while not inputs.ready():
            if tasks[0].done():
                tasks[0].result()
                raise RuntimeError("ROS spin stopped before robot inputs became ready")
            await asyncio.sleep(0.5)

        if inputs.position is None or inputs.battery_voltage is None:
            raise RuntimeError("Robot observations are missing")

        def hello_data() -> dict:
            if not inputs.ready() or inputs.position is None or inputs.battery_voltage is None:
                raise RuntimeError("Robot observations are not ready for hello")
            return {
                **manager.status_data(inputs.position, inputs.battery_voltage),
                "pending_count": len(adapter.unacknowledged_events),
            }

        # Background tasks
        tasks.append(
            asyncio.create_task(
                status_loop(adapter, manager, inputs), name="status_loop"
            )
        )

        tasks.append(
            asyncio.create_task(
                manager.command_loop(), name="command_loop"
            )
        )
        tasks.append(asyncio.create_task(
            motion_safety_loop(manager, navigator, inputs), name="motion_safety"
        ))
        if os.environ.get("ROBOT_RECOVERY_HEARTBEAT") == "1":
            tasks.append(asyncio.create_task(
                recovery_heartbeat_loop(adapter, manager), name="recovery_heartbeat"
            ))

        if debug:
            tasks.append(
                asyncio.create_task(
                    debug_loop(adapter, manager, inputs), name="debug_loop"
                )
            )

        tasks.append(
            asyncio.create_task(
                adapter.run(hello_data, manager.reconcile_finished_patrol), name="server_adapter"
            )
        )

        # Detect unexpected task termination
        done, _ = await asyncio.wait(
            tasks,
            return_when=asyncio.FIRST_COMPLETED,
        )

        for task in done:
            task.result()

    finally:

        manager.request_shutdown()

        # Stop accepting commands, but keep ROS spinning until action cleanup finishes.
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

        await asyncio.gather(
            *tasks,
            return_exceptions=True,
        )

        if inputs is not None:
            inputs.destroy_node()

        if rclpy.ok():
            rclpy.shutdown()


class TaskNameFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        record.task_name = task.get_name() if task is not None else "-"
        return True


def configure_logging(log_path: Path, level: str = "INFO") -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handlers = [
        logging.StreamHandler(),
        RotatingFileHandler(log_path, maxBytes=5_000_000, backupCount=3, encoding="utf-8"),
    ]
    for handler in handlers:
        handler.addFilter(TaskNameFilter())
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] pid=%(process)d [%(task_name)s] "
               "%(name)s.%(funcName)s:%(lineno)d | %(message)s",
        handlers=handlers,
    )
    # WebSocket debug logs may contain authorization headers and image payloads.
    logging.getLogger("websockets").setLevel(logging.WARNING)


def cli() -> None:

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--debug",
        action="store_true",
    )

    parser.add_argument("--use-sim-time", action="store_true")
    parser.add_argument("--log-file", type=Path, default=Path.home() / "jubjub_client" / "logs" / "jubjub.log")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    args = parser.parse_args()

    configure_logging(args.log_file, args.log_level)

    asyncio.run(main(debug=args.debug, use_sim_time=args.use_sim_time))


if __name__ == "__main__":
    cli()
