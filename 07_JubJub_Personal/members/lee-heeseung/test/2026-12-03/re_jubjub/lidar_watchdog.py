"""라이다가 살아있는지 보고 /jubjub/lidar_healthy로 알린다. /scan_raw가 멈추면 드라이버를 재시작."""
import os
import signal
import time
from pathlib import Path

from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import LaserScan
from std_msgs.msg import Bool

try:
    from .common import spin
except ImportError:   # python3 lidar_watchdog.py 로 바로 실행할 때
    from common import spin

# 상태 이름: (raw 정상, scan 정상) → 상태
STATES = {(True, True): "HEALTHY", (False, False): "DRIVER_FAULT",
          (True, False): "FILTER_FAULT", (False, True): "INCONSISTENT"}


class LidarWatchdog(Node):

    def __init__(self):
        super().__init__("lidar_watchdog")
        self.declare_parameter("scan_timeout", 2.0)
        self.declare_parameter("check_interval", 0.5)
        self.scan_timeout = self.get_parameter("scan_timeout").value
        self.check_interval = self.get_parameter("check_interval").value

        self.last_raw_scan_at = None
        self.last_scan_at = None
        self.state = None
        self.started_at = time.monotonic()
        self.last_restart_at = 0.0

        self.create_subscription(LaserScan, "/scan_raw", self.on_raw_scan, qos_profile_sensor_data)
        self.create_subscription(LaserScan, "/scan", self.on_scan, qos_profile_sensor_data)
        self.health_pub = self.create_publisher(Bool, "/jubjub/lidar_healthy", 10)
        self.create_timer(self.check_interval, self.check_health)
        self.get_logger().info("LidarWatchdog started")

    def on_raw_scan(self, msg):
        self.last_raw_scan_at = time.monotonic()

    def on_scan(self, msg):
        self.last_scan_at = time.monotonic()

    def is_fresh(self, last_received_at, now):
        return last_received_at is not None and now - last_received_at < self.scan_timeout

    def check_health(self):
        now = time.monotonic()
        raw_healthy = self.is_fresh(self.last_raw_scan_at, now)
        scan_healthy = self.is_fresh(self.last_scan_at, now)

        state = STATES[(raw_healthy, scan_healthy)]
        if state != self.state:   # 상태가 바뀔 때만 로그
            log = self.get_logger().info if state == "HEALTHY" else self.get_logger().warning
            log(f"{self.state} -> {state}")
            self.state = state

        self.health_pub.publish(Bool(data=raw_healthy and scan_healthy))

        # 장치는 있는데 raw가 안 오면: 켜진 지 5초 지났고, 10초에 한 번만 드라이버 재시작
        if (not raw_healthy and Path("/dev/lidar").exists()
                and now - self.started_at > 5.0 and now - self.last_restart_at > 10.0):
            self.last_restart_at = now
            for pid in lidar_driver_pids():
                self.get_logger().warning(f"Restarting stale sllidar_node pid={pid}")
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass


def lidar_driver_pids(proc: Path = Path("/proc")) -> list[int]:
    """sllidar_node 프로세스만 고른다 (나머지 bringup은 그대로)."""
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
    spin(LidarWatchdog, args)


if __name__ == "__main__":
    main()
