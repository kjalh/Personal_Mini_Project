# 로봇 센서·라이다 감시·경로 발행 (라이다 감시 내장)

import math
import os
import subprocess
import time

from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav_msgs.msg import OccupancyGrid, Path
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rclpy.time import Time
from sensor_msgs.msg import CompressedImage, LaserScan
from std_msgs.msg import UInt16
from tf2_ros import Buffer, TransformException, TransformListener

# ===== 설정 =====
MIN_VOLT = 10.0        # 배터리 하한(V)
MAX_AGE = 5.0          # 위치(TF)·배터리 유효 시간(초)
LIDAR_TIMEOUT = 2.0    # /scan_raw, /scan 끊김 판정(초)
LIDAR_RESTART = 10.0   # 라이다 드라이버 재시작 유예·쿨다운(초)
CAMERA_TIMEOUT = 5.0   # 카메라 JPEG 끊김 판정(초)
TRAIL_STEP = 0.2       # 지나온 경로 점 간격(m)
# ================

LIDAR_STATES = {(True, True): '정상', (False, False): '드라이버 끊김',
                (True, False): '필터 끊김', (False, True): '이상함'}


class RobotInputs(Node):

    def __init__(self):
        super().__init__('jubjub_robot_inputs')
        self.last_position = self.map = self.lidar_state = None
        self.battery_voltage = 0.0
        self.at = {'battery': -1e9, 'raw': -1e9, 'scan': -1e9, 'camera': -1e9}
        self.lidar_restart_at = time.monotonic()
        self.trail = []

        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)

        self.create_subscription(UInt16, '/ros_robot_controller/battery', self._on_battery, 10)
        self.create_subscription(LaserScan, '/scan_raw', lambda _: self.at.update(raw=time.monotonic()), qos_profile_sensor_data)
        self.create_subscription(LaserScan, '/scan', lambda _: self.at.update(scan=time.monotonic()), qos_profile_sensor_data)
        self.create_subscription(CompressedImage, '/depth_cam/rgb/image_raw/compressed', self._on_camera, qos_profile_sensor_data)
        self.create_subscription(OccupancyGrid, '/map', lambda m: setattr(self, 'map', m), latched)

        self.route_pub = self.create_publisher(Path, '/patrol_route', latched)
        self.trail_pub = self.create_publisher(Path, '/patrol_trail', latched)
        self.initial_pose_pub = self.create_publisher(PoseWithCovarianceStamped, '/initialpose', 10)
        self.create_timer(0.5, self.check_lidar)

    def _on_battery(self, msg):
        self.battery_voltage, self.at['battery'] = msg.data / 1000, time.monotonic()

    def _on_camera(self, msg):
        if msg.data and ('jpeg' in msg.format.lower() or 'jpg' in msg.format.lower()):
            self.at['camera'] = time.monotonic()

    def check_lidar(self):   # 0.5초마다 라이다 확인 → 드라이버 끊기면 재시작
        now = time.monotonic()
        raw_ok = now - self.at['raw'] <= LIDAR_TIMEOUT
        scan_ok = now - self.at['scan'] <= LIDAR_TIMEOUT
        state = LIDAR_STATES[raw_ok, scan_ok]
        if state != self.lidar_state:
            print(f'라이다: {self.lidar_state} → {state}')
            self.lidar_state = state
        if not raw_ok and os.path.exists('/dev/lidar') and now - self.lidar_restart_at > LIDAR_RESTART:
            self.lidar_restart_at = now
            print('라이다 드라이버 다시 켜기')
            subprocess.run(['pkill', '-x', 'sllidar_node'])

    def pose(self):   # TF map→base_footprint 위치. 없거나 오래됐으면 None
        try:
            t = self.tf_buffer.lookup_transform('map', 'base_footprint', Time())
        except TransformException:
            return None
        s = t.header.stamp
        age = self.get_clock().now().nanoseconds / 1e9 - (s.sec + s.nanosec / 1e9)
        p, q = t.transform.translation, t.transform.rotation
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
        if -0.5 <= age <= MAX_AGE and all(math.isfinite(v) for v in (p.x, p.y, yaw)):
            self.last_position = {'x': p.x, 'y': p.y, 'yaw': yaw}
            return self.last_position
        return None

    def volt(self):
        return self.battery_voltage if time.monotonic() - self.at['battery'] <= MAX_AGE else 0.0

    def broken(self):
        now = time.monotonic()
        checks = {'pose': self.pose() is None,
                  'lidar': now - min(self.at['raw'], self.at['scan']) > LIDAR_TIMEOUT,
                  'camera': now - self.at['camera'] > CAMERA_TIMEOUT}
        return [k for k, bad in checks.items() if bad]

    def battery_low(self):
        return self.volt() < MIN_VOLT

    def to_pose(self, x, y, yaw=0.0):
        p = PoseStamped()
        p.header.frame_id, p.header.stamp = 'map', self.get_clock().now().to_msg()
        p.pose.position.x, p.pose.position.y = float(x), float(y)
        p.pose.orientation.z, p.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        return p

    def _pub_path(self, pub, points):
        msg = Path()
        msg.header.frame_id = 'map'
        msg.poses = [self.to_pose(x, y) for x, y in points]
        pub.publish(msg)

    def show_route(self, points):
        self._pub_path(self.route_pub, points)
        self.trail.clear()
        self._pub_path(self.trail_pub, self.trail)

    def add_trail(self):
        p = self.pose()
        if p and (not self.trail or math.dist(self.trail[-1], (p['x'], p['y'])) >= TRAIL_STEP):
            self.trail.append((p['x'], p['y']))
            self._pub_path(self.trail_pub, self.trail)
            return True
        return False

    def set_initial_pose(self):   # AMCL에 원점 (0, 0), 0° 초기 위치 알림
        msg = PoseWithCovarianceStamped()
        msg.header.frame_id = 'map'
        msg.pose.pose.orientation.w = 1.0
        msg.pose.covariance[0] = msg.pose.covariance[7] = 0.25
        msg.pose.covariance[35] = 0.07
        self.initial_pose_pub.publish(msg)
