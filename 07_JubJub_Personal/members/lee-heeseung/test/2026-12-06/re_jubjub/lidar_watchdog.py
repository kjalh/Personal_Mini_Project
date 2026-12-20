# 라이다 감시 (따로 켠다: python3 -m re_jubjub.lidar_watchdog)
# /scan_raw(드라이버)와 /scan(필터)이 둘 다 오면 정상. CHECK_EVERY마다 /jubjub/lidar_healthy로 알린다 (robot_inputs가 받음).
# /scan_raw가 끊기면 sllidar_node를 꺼서 다시 켜지게 한다 (나머지 bringup은 그대로).

import os
import signal
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import LaserScan
from std_msgs.msg import Bool

# ===== 설정 =====
SCAN_TIMEOUT = 2.0   # 스캔이 이 시간(초) 안 오면 끊긴 것
CHECK_EVERY = 0.5    # 확인해서 알리는 간격(초)
# ================

STATES = {(True, True): '정상', (False, False): '드라이버 끊김',   # (/scan_raw 옴, /scan 옴) → 상태 이름
          (True, False): '필터 끊김', (False, True): '이상함'}


class LidarWatchdog(Node):

    def __init__(self):
        super().__init__('lidar_watchdog')
        self.raw_at = None      # /scan_raw를 마지막으로 받은 시각
        self.scan_at = None     # /scan을 마지막으로 받은 시각
        self.state = None
        self.started_at = time.monotonic()
        self.restart_at = 0.0   # 드라이버를 마지막으로 끈 시각
        self.create_subscription(LaserScan, '/scan_raw', self.on_raw, qos_profile_sensor_data)
        self.create_subscription(LaserScan, '/scan', self.on_scan, qos_profile_sensor_data)
        self.health_pub = self.create_publisher(Bool, '/jubjub/lidar_healthy', 10)
        self.create_timer(CHECK_EVERY, self.check)
        print('라이다 감시 시작')

    def on_raw(self, msg):
        self.raw_at = time.monotonic()

    def on_scan(self, msg):
        self.scan_at = time.monotonic()

    def check(self):   # 상태가 바뀌면 찍고, 정상인지 보내고, 드라이버가 멈췄으면 다시 켠다
        now = time.monotonic()
        raw_ok = self.raw_at is not None and now - self.raw_at < SCAN_TIMEOUT
        scan_ok = self.scan_at is not None and now - self.scan_at < SCAN_TIMEOUT
        state = STATES[raw_ok, scan_ok]
        if state != self.state:
            print(f'라이다: {self.state} → {state}')
            self.state = state
        self.health_pub.publish(Bool(data=raw_ok and scan_ok))
        # 드라이버 다시 켜기: 켜고 5초 뒤부터, 10초에 한 번만
        if not raw_ok and Path('/dev/lidar').exists() and now - self.started_at > 5.0 and now - self.restart_at > 10.0:
            self.restart_at = now
            for pid in driver_pids():
                print('멈춘 sllidar_node 다시 켜기: pid', pid)
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass


def driver_pids():   # sllidar_node 프로세스 번호들 (/proc에서 이름으로 찾는다)
    pids = []
    for d in Path('/proc').iterdir():
        try:
            if d.name.isdigit() and (d / 'comm').read_text().strip() == 'sllidar_node':
                pids.append(int(d.name))
        except (OSError, UnicodeError):
            pass
    return pids


def main():
    rclpy.init()
    node = LidarWatchdog()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
