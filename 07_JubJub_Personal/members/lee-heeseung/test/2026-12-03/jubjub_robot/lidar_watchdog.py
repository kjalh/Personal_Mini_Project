
import os
import signal
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data

from sensor_msgs.msg import LaserScan
from std_msgs.msg import Bool


class LidarWatchdog(Node):

    def __init__(self):
        super().__init__("lidar_watchdog")

        # Parameters
        self.declare_parameter("scan_timeout", 2.0)
        self.declare_parameter("check_interval", 0.5)

        self.scan_timeout = (
            self.get_parameter("scan_timeout").value
        )
        self.check_interval = (
            self.get_parameter("check_interval").value
        )

        # State
        self.last_raw_scan_at = None
        self.last_scan_at = None
        self.state = None
        self.started_at = time.monotonic()
        self.last_restart_at = 0.0

        # Subscribers
        self.raw_scan_sub = self.create_subscription(
            LaserScan,
            "/scan_raw",
            self.on_raw_scan,
            qos_profile_sensor_data,
        )

        self.scan_sub = self.create_subscription(
            LaserScan,
            "/scan",
            self.on_scan,
            qos_profile_sensor_data,
        )

        # Publisher
        self.health_pub = self.create_publisher(
            Bool,
            "/jubjub/lidar_healthy",
            10,
        )

        # Timer
        self.timer = self.create_timer(
            self.check_interval,
            self.check_health,
        )

        self.get_logger().info("LidarWatchdog started")

    def on_raw_scan(self, msg):
        self.last_raw_scan_at = time.monotonic()

    def on_scan(self, msg):
        self.last_scan_at = time.monotonic()

    def is_fresh(self, last_received_at, now):
        if last_received_at is None:
            return False

        return (
            now - last_received_at < self.scan_timeout
        )

    def check_health(self):
        now = time.monotonic()

        raw_healthy = self.is_fresh(
            self.last_raw_scan_at, now
        )

        scan_healthy = self.is_fresh(
            self.last_scan_at, now
        )

        if raw_healthy and scan_healthy:
            state = "HEALTHY"

        elif not raw_healthy and not scan_healthy:
            state = "DRIVER_FAULT"

        elif raw_healthy and not scan_healthy:
            state = "FILTER_FAULT"

        else:
            state = "INCONSISTENT"

        # Log only when state changes
        if state != self.state:
            message = f"{self.state} -> {state}"

            if state == "HEALTHY":
                self.get_logger().info(message)
            else:
                self.get_logger().warning(message)

            self.state = state

        # Publish heartbeat
        self.health_pub.publish(
            Bool(data=raw_healthy and scan_healthy)
        )

        if (not raw_healthy and Path("/dev/lidar").exists()
            and now - self.started_at > 5.0
            and now - self.last_restart_at > 10.0):
            self.last_restart_at = now
            for pid in lidar_driver_pids():
                self.get_logger().warning(f"Restarting stale sllidar_node pid={pid}")
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass


def lidar_driver_pids(proc: Path = Path("/proc")) -> list[int]:
    """Select only the A1 driver, leaving the rest of bringup running."""
    result = []
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                if (entry / "comm").read_text().strip() == "sllidar_node":
                    result.append(int(entry.name))
            except (OSError, UnicodeError):
                continue
    return result


def main(args=None):
    rclpy.init(args=args)
    node = None

    try:
        node = LidarWatchdog()
        rclpy.spin(node)

    except KeyboardInterrupt:
        pass

    finally:
        if node is not None:
            node.destroy_node()

        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
