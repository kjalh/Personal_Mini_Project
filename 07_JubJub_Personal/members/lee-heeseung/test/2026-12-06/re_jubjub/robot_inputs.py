# 로봇 센서 받기: 지도 위 위치(TF), 배터리, 라이다 상태, 카메라.
# 순찰 경로 그림(/patrol_route, /patrol_trail)과 처음 위치(/initialpose)도 여기서 보낸다.

import math
import time

from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav_msgs.msg import OccupancyGrid, Path
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rclpy.time import Time
from sensor_msgs.msg import CompressedImage
from std_msgs.msg import Bool, UInt16
from tf2_ros import Buffer, TransformException, TransformListener

# ===== 설정 =====
MIN_VOLT = 10.0        # 배터리가 이 전압(V)보다 낮으면 출발 안 함. 순찰 중이면 다음 점으로 가기 전에 집으로
MAX_AGE = 5.0          # 배터리 값이나 TF 위치가 이 시간(초)보다 오래되면 모른다고 본다
LIDAR_TIMEOUT = 3.0    # /jubjub/lidar_healthy가 이 시간(초) 안 오면 라이다 고장 (원래 jubjub와 같음)
CAMERA_TIMEOUT = 5.0   # 카메라 JPEG가 이 시간(초) 안 오면 카메라 고장 (12-04 patrol.py와 같음)
TRAIL_STEP = 0.2       # 이만큼(m) 움직일 때마다 지나온 경로에 점을 찍는다
# ================


class RobotInputs(Node):

    def __init__(self):
        super().__init__('jubjub_robot_inputs')
        self.position = None        # 지금 위치 {'x', 'y', 'yaw'}. 모르면 None
        self.last_position = None   # 마지막으로 안 위치 (위치가 고장 나도 에러에 넣어 보낸다)
        self.battery_voltage = None
        self.battery_at = 0.0       # 배터리 값을 마지막으로 받은 시각 (time.monotonic)
        self.lidar_healthy = False
        self.lidar_at = 0.0
        self.camera_at = 0.0
        self.trail = []             # 지나온 경로 [(x, y), ...]
        self.map = None             # 지도 (map_server가 처음에 한 번 보낸다. 복도 찾기에 쓴다)
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)
        self.create_subscription(UInt16, '/ros_robot_controller/battery', self.on_battery, 10)
        self.create_subscription(Bool, '/jubjub/lidar_healthy', self.on_lidar, 10)
        self.create_subscription(CompressedImage, '/depth_cam/rgb/image_raw/compressed', self.on_camera,
                                 qos_profile_sensor_data)   # 카메라가 어떤 QoS로 보내도 받게
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)   # viewer를 나중에 켜도 받게
        self.create_subscription(OccupancyGrid, '/map', self.on_map, latched)        # 지도도 한 번만 와서 지난 것을 받는다
        self.route_pub = self.create_publisher(Path, '/patrol_route', latched)   # 갈 경로 (viewer.html이 그린다)
        self.trail_pub = self.create_publisher(Path, '/patrol_trail', latched)   # 지나온 경로
        self.initial_pose_pub = self.create_publisher(PoseWithCovarianceStamped, '/initialpose', 10)

    def on_battery(self, msg):   # mV → V
        self.battery_voltage = msg.data / 1000
        self.battery_at = time.monotonic()

    def on_lidar(self, msg):     # lidar_watchdog.py가 0.5초마다 보낸다
        self.lidar_healthy = msg.data
        self.lidar_at = time.monotonic()

    def on_map(self, msg):       # 지도 (복도 찾기에 쓴다)
        self.map = msg

    def on_camera(self, msg):    # JPEG 영상이 오면 카메라 정상
        fmt = msg.format.lower()
        if msg.data and ('jpeg' in fmt or 'jpg' in fmt):
            self.camera_at = time.monotonic()

    def refresh_pose(self):   # TF map→base_footprint로 지금 위치를 읽는다. 못 읽거나 오래됐으면 None
        try:
            t = self.tf_buffer.lookup_transform('map', 'base_footprint', Time())
        except TransformException:
            self.position = None
            return
        now = self.get_clock().now()
        age = (now - Time.from_msg(t.header.stamp, clock_type=now.clock_type)).nanoseconds / 1e9
        p, q = t.transform.translation, t.transform.rotation
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
        if -0.5 <= age <= MAX_AGE and all(math.isfinite(v) for v in (p.x, p.y, yaw)):   # 시계 차이로 0.5초 미래까지는 봐준다
            self.position = self.last_position = {'x': p.x, 'y': p.y, 'yaw': yaw}
        else:
            self.position = None

    def ready(self):   # 서버에 보낼 위치와 배터리 값이 있다
        self.refresh_pose()
        return (self.position is not None and self.battery_voltage is not None
                and time.monotonic() - self.battery_at <= MAX_AGE and 0 < self.battery_voltage <= 100)

    def broken(self):   # 고장 난 것 목록: 위치, 라이다, 카메라. 하나라도 있으면 그 자리에 선다 (12-04 patrol.py와 같음)
        self.refresh_pose()
        now = time.monotonic()
        checks = {'pose': self.position is None,
                  'lidar': not self.lidar_healthy or now - self.lidar_at > LIDAR_TIMEOUT,
                  'camera': now - self.camera_at > CAMERA_TIMEOUT}
        return [name for name, bad in checks.items() if bad]

    def battery_low(self):   # 배터리 값이 없거나, MAX_AGE 넘게 안 왔거나, MIN_VOLT보다 낮다
        return (self.battery_voltage is None or time.monotonic() - self.battery_at > MAX_AGE
                or self.battery_voltage < MIN_VOLT)

    def show_route(self, points):   # 순찰 시작: 갈 경로를 그리고 지나온 경로는 지운다
        self.route_pub.publish(self.path(points))
        self.trail.clear()
        self.trail_pub.publish(self.path(self.trail))

    def add_trail(self):   # 움직이는 중에 자주 부른다: TRAIL_STEP만큼 움직일 때마다 지나온 경로에 점을 찍는다. 찍었으면 True
        p = self.position
        if p and (not self.trail or math.dist(self.trail[-1], (p['x'], p['y'])) >= TRAIL_STEP):
            self.trail.append((p['x'], p['y']))
            self.trail_pub.publish(self.path(self.trail))
            return True
        return False

    def set_initial_pose(self):   # Nav2(AMCL)에 로봇이 지도 원점 (0, 0)에 0° 방향으로 있다고 알려 준다
        msg = PoseWithCovarianceStamped()
        msg.header.frame_id = 'map'
        msg.pose.pose.orientation.w = 1.0
        self.initial_pose_pub.publish(msg)

    def to_pose(self, x, y, yaw=0.0):   # 지도 좌표 → PoseStamped (Nav2 목표와 경로 그림에 같이 쓴다)
        p = PoseStamped()
        p.header.frame_id = 'map'
        p.header.stamp = self.get_clock().now().to_msg()
        p.pose.position.x, p.pose.position.y = float(x), float(y)
        p.pose.orientation.z, p.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        return p

    def path(self, points):   # [(x, y), ...] → Path
        msg = Path()
        msg.header.frame_id = 'map'
        msg.poses = [self.to_pose(x, y) for x, y in points]
        return msg
