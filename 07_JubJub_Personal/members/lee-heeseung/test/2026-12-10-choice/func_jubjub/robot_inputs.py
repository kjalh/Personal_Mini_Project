# [센서 · 라이다 감시] 센서 값 읽기, 라이다 자동 복구, 경로 발행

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
MIN_VOLT = 10.0        # 배터리 하한(V) — 이보다 낮으면 출발 거절·귀가
MAX_AGE = 5.0          # 위치·배터리 값이 5초 넘게 안 오면 모름 처리
LIDAR_TIMEOUT = 2.0    # 라이다가 2초 넘게 안 오면 고장
LIDAR_RESTART = 10.0   # 라이다 재시작 후 10초간 대기 (무한 재시작 방지)
CAMERA_TIMEOUT = 5.0   # 카메라가 5초 넘게 안 오면 고장
TRAIL_STEP = 0.2       # 0.2m 이동마다 지나온 길에 점 기록
PLAN_STEP = 0.2        # 실시간 경로(/plan)를 0.2m 간격으로 줄여 전송
PLAN_EVERY = 1.0       # 실시간 경로(patrol_plan) 최대 전송 간격 (초)
# ================

LIDAR_STATES = {(True, True): '정상', (False, False): '드라이버 끊김',
                (True, False): '필터 끊김', (False, True): '이상함'}


class RobotInputs(Node):

    # ===== 1. ROS 센서 연결 =====
    def __init__(self):
        super().__init__('jubjub_robot_inputs')   # ROS2 노드 이름 등록
        self.last_position = self.map = self.lidar_state = None
        self.battery_voltage = 0.0
        self.at = {'battery': -1e9, 'raw': -1e9, 'scan': -1e9, 'camera': -1e9}
        self.lidar_restart_at = time.monotonic()   # time.monotonic: 경과 시간 측정용 타이머(초)
        self.trail = []
        self.plan = []         # Nav2 실시간 경로(/plan) 최신 점 목록
        self.plan_dirty = False
        self.plan_at = 0.0     # 마지막으로 patrol_plan을 꺼낸 시각

        # Buffer / TransformListener: 지도 위 로봇 위치(TF)를 계속 받아 저장하는 ROS 장치
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)
        # QoSProfile(TRANSIENT_LOCAL): 나중에 켜진 화면도 마지막 지도·경로를 바로 받게 기억
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)

        # create_subscription: ROS 토픽 받기 등록 (배터리·라이다·카메라·지도)
        self.create_subscription(UInt16, '/ros_robot_controller/battery', self._on_battery, 10)
        self.create_subscription(LaserScan, '/scan_raw', lambda _: self.at.update(raw=time.monotonic()), qos_profile_sensor_data)
        self.create_subscription(LaserScan, '/scan', lambda _: self.at.update(scan=time.monotonic()), qos_profile_sensor_data)
        self.create_subscription(CompressedImage, '/depth_cam/rgb/image_raw/compressed', self._on_camera, qos_profile_sensor_data)
        # setattr(self, 'map', m): self.map = m 과 동일 (한 줄 람다에서 대입할 때 사용)
        self.create_subscription(OccupancyGrid, '/map', lambda m: setattr(self, 'map', m), latched)
        self.create_subscription(Path, '/plan', self._on_plan, 10)   # Nav2 실시간 회피 경로 (viewer 파란선 → 서버 patrol_plan)

        # create_publisher: ROS 토픽 보내기 창구 생성 (갈 경로·지나온 길·초기 위치)
        self.route_pub = self.create_publisher(Path, '/patrol_route', latched)   # viewer 빨간선 (전체 예정, 시작 1회)
        self.trail_pub = self.create_publisher(Path, '/patrol_trail', latched)   # viewer 초록선 (지나온 길, 0.2m마다)
        self.initial_pose_pub = self.create_publisher(PoseWithCovarianceStamped, '/initialpose', 10)
        self.create_timer(0.5, self.check_lidar)   # create_timer: 0.5초마다 check_lidar 자동 실행

    def _on_battery(self, msg):   # 배터리 mV → V 변환
        self.battery_voltage, self.at['battery'] = msg.data / 1000, time.monotonic()

    def _on_camera(self, msg):    # 카메라 영상 수신 시각 기록
        if msg.data and ('jpeg' in msg.format.lower() or 'jpg' in msg.format.lower()):
            self.at['camera'] = time.monotonic()

    def _on_plan(self, msg):      # Nav2 실시간 경로(/plan)를 0.2m 간격으로 줄여 저장
        # round(..., 3): 좌표를 소수점 3자리(1mm)로 정리해 중복 비교·용량 절감
        raw = [(round(ps.pose.position.x, 3), round(ps.pose.position.y, 3)) for ps in msg.poses]
        pts = []
        for p in raw:
            if not pts or math.dist(pts[-1], p) >= PLAN_STEP:
                pts.append(p)
        if raw and pts[-1] != raw[-1]:   # 마지막 도착점은 항상 유지
            pts.append(raw[-1])
        if pts != self.plan:             # 이전과 달라졌을 때만 전송 대상 표시
            self.plan, self.plan_dirty = pts, True

    # ===== 2. 라이다 감시 · 자동 복구 =====
    def check_lidar(self):   # 라이다가 멈추면 드라이버만 꺼서 자동 재시작
        now = time.monotonic()
        raw_ok = now - self.at['raw'] <= LIDAR_TIMEOUT
        scan_ok = now - self.at['scan'] <= LIDAR_TIMEOUT
        state = LIDAR_STATES[raw_ok, scan_ok]
        if state != self.lidar_state:
            print(f'라이다: {self.lidar_state} → {state}')
            self.lidar_state = state
        # os.path.exists: USB 포트에 라이다가 꽂혀 있는지 확인
        if not raw_ok and os.path.exists('/dev/lidar') and now - self.lidar_restart_at > LIDAR_RESTART:
            self.lidar_restart_at = now
            print('라이다 드라이버 다시 켜기')
            subprocess.run(['pkill', '-x', 'sllidar_node'])   # subprocess.run: 터미널 명령 실행 (해당 프로세스만 종료)

    # ===== 3. 위치 · 고장 확인 =====
    def pose(self):   # 지도 위 로봇 현재 위치(x, y, 보는 방향) 읽기. 못 찾으면 None
        try:
            # lookup_transform: 지도(map) 기준으로 로봇(base_footprint)의 최신 위치·방향 조회
            t = self.tf_buffer.lookup_transform('map', 'base_footprint', Time())
        except TransformException:
            return None
        s = t.header.stamp
        age = self.get_clock().now().nanoseconds / 1e9 - (s.sec + s.nanosec / 1e9)   # get_clock().now(): ROS 현재 시각
        p, q = t.transform.translation, t.transform.rotation
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))   # math.atan2: 보는 각도(라디안)
        if -0.5 <= age <= MAX_AGE and all(math.isfinite(v) for v in (p.x, p.y, yaw)):    # math.isfinite: 정상 숫자인지 확인
            self.last_position = {'x': p.x, 'y': p.y, 'yaw': yaw}
            return self.last_position
        return None

    def volt(self):   # 배터리 전압(V). 5초 넘게 안 오면 0
        return self.battery_voltage if time.monotonic() - self.at['battery'] <= MAX_AGE else 0.0

    def broken(self):   # 끊긴 센서 목록 (정상이면 빈 목록)
        now = time.monotonic()
        checks = {'pose': self.pose() is None,
                  'lidar': now - min(self.at['raw'], self.at['scan']) > LIDAR_TIMEOUT,
                  'camera': now - self.at['camera'] > CAMERA_TIMEOUT}
        return [k for k, bad in checks.items() if bad]

    def battery_low(self):   # 배터리 10V 미만 여부
        return self.volt() < MIN_VOLT

    # ===== 4. 경로 · 초기 위치 =====
    def to_pose(self, x, y, yaw=0.0):   # 좌표를 ROS 위치 형식으로 변환 (주행 목표에도 사용)
        p = PoseStamped()
        p.header.frame_id, p.header.stamp = 'map', self.get_clock().now().to_msg()
        p.pose.position.x, p.pose.position.y = float(x), float(y)
        # math.sin / cos: 평면 각도(yaw)를 ROS 회전값(쿼터니언)으로 변환
        p.pose.orientation.z, p.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        return p

    def _pub_path(self, pub, points):   # 점 목록을 선으로 묶어 뷰어에 전송
        msg = Path()
        msg.header.frame_id = 'map'
        msg.poses = [self.to_pose(x, y) for x, y in points]
        pub.publish(msg)   # publish: 토픽으로 메시지 발행

    def show_route(self, points=()):   # 갈 경로 표시 + 지나온 길·실시간 경로 초기화 (인자 없으면 경로 지우기)
        self._pub_path(self.route_pub, points)
        self.trail, self.plan, self.plan_dirty, self.plan_at = [], [], False, 0.0
        self._pub_path(self.trail_pub, self.trail)

    def take_plan(self):   # 바뀐 실시간 경로(/plan)가 있고 1초 쿨다운이 지났으면 꺼내고, 아니면 None
        now = time.monotonic()
        if not self.plan_dirty or now - self.plan_at < PLAN_EVERY:
            return None
        self.plan_dirty, self.plan_at = False, now
        return list(self.plan)

    def add_trail(self):   # 0.2m 움직일 때마다 지나온 점 기록
        p = self.pose()
        if p and (not self.trail or math.dist(self.trail[-1], (p['x'], p['y'])) >= TRAIL_STEP):   # math.dist: 두 점 거리(m)
            self.trail.append((p['x'], p['y']))
            self._pub_path(self.trail_pub, self.trail)
            return True
        return False

    def set_initial_pose(self, x=0.0, y=0.0, yaw=0.0):   # 지정한 좌표·방향(기본 원점 정면)으로 로봇 위치 알림
        msg = PoseWithCovarianceStamped()
        msg.header.frame_id = 'map'
        msg.pose.pose.position.x, msg.pose.pose.position.y = float(x), float(y)
        # math.sin / cos: 평면 각도(yaw)를 ROS 회전값(쿼터니언)으로 변환
        msg.pose.pose.orientation.z, msg.pose.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        msg.pose.covariance[0] = msg.pose.covariance[7] = 0.25   # 약간 어긋나도 위치를 잡게 허용 오차 설정
        msg.pose.covariance[35] = 0.07
        self.initial_pose_pub.publish(msg)
