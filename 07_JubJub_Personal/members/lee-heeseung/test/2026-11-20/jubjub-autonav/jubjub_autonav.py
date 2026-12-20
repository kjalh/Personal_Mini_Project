#!/usr/bin/env python3
# encoding: utf-8
# 줍줍 자율주행 (주행만): 저장한 SLAM 지도 위에서 위치를 잡고 Nav2로 목표/순찰 지점까지 이동한다.
# 지도에 없는 물체는 라이다 + depth 카메라로 보고 피해 간다.
# 쓰레기 인식·팔 동작은 나중에 따로 붙인다. SLAM 생성 파일과 주행 파일로도 나중에 나눈다.
# 로봇 Ubuntu + ROS2 Humble용. colcon 빌드 없이 파일 하나로 실행한다.
#
# 참고한 제조사 예제(robot/JetRover, 읽기 전용):
#   08_자율주행_지도/navigation/launch/navigation.launch.py              → nav 명령의 실행 구성
#   09_예제/example/example/navigation_transport/navigation_transport.py → BasicNavigator 목표 전송/피드백 루프
#   09_예제/example/example/rgbd_function/track_and_grab.py              → depth 픽셀 → 카메라 좌표 공식
#
# 사용 순서 (터미널마다 source /opt/ros/humble/setup.zsh; source ~/ros2_ws/install/setup.zsh)
#   0) sudo systemctl stop start_app_node.service                   # 제조사 자동 실행 끄기 (카메라·라이다 충돌 방지)
#   1) python3 jubjub_autonav.py nav --map room-01 --no-rviz         # 지도+AMCL+Nav2+센서 (계속 켜 둠)
#   2) python3 jubjub_autonav.py start --x .. --y .. --yaw ..        # 지도 위 실제 위치 알려주기
#   3) python3 jubjub_autonav.py go --x .. --y .. --yaw ..           # 목표 하나로 이동
#   4) python3 jubjub_autonav.py mark p1 --x .. --y .. --yaw ..      # 순찰 지점 저장 (좌표 없이 쓰면 현재 위치)
#   5) python3 jubjub_autonav.py patrol --route p1,p2                # 지점 순서대로 순찰
# 2026-11-20 로봇에서 nav / start / go(소화기 회피)까지 확인했다. patrol은 아직 실제로 돌려보지 않았다.

# =====================================================================
# ▼▼▼ 직접 수정하는 설정값(하이퍼파라미터) ▼▼▼
# =====================================================================

# --- 지도 / 좌표 ---
MAP_DIR = '~/jubjub-maps'          # 11-18 매핑 스크립트가 지도를 저장한 폴더
DEFAULT_MAP = 'room-01'            # 기본 지도 이름 (MAP_DIR/<이름>/map.yaml)
POINTS_FILE = 'points.json'        # 지도 폴더 안에 저장할 지점 목록 파일 이름
MAP_FRAME = 'map'
START_POSE = (0.0, 0.0, 0.0)       # 시작 좌표 (x[m], y[m], yaw[deg]). (0,0,0) = 매핑을 시작한 자리·방향
                                   # 'start' 지점을 mark 해두면 이 값보다 우선한다.
START_RETRY = 10                   # start 명령이 초기 위치를 다시 보내는 최대 횟수 (1초 간격)
START_TOLERANCE_M = 0.15           # 이 거리 안으로 AMCL 위치가 바뀌면 시작 좌표 적용 성공
START_TOLERANCE_DEG = 10.0         # 이 각도 안으로 바뀌면 성공

# --- 순찰 ---
PATROL_ROUTE = []                  # 순찰 순서. 비우면 points.json의 'start'를 뺀 모든 지점 순서대로
PATROL_LAPS = 1                    # 순찰 반복 횟수
RETURN_TO_START = True             # 순찰을 마치면 시작 좌표로 복귀
WAYPOINT_PAUSE_SEC = 1.0           # 순찰 지점 도착 후 멈춰 있는 시간

# --- Nav2 주행 속도 (nav 실행 시 velocity_smoother 상한으로 적용) ---
NAV_MAX_LINEAR = 0.20              # m/s   (예제 기본 0.26)
NAV_MAX_ANGULAR = 0.8              # rad/s (예제 기본 1.0)
NAV_MAX_ACCEL_LINEAR = 2.5         # m/s^2
NAV_MAX_ACCEL_ANGULAR = 3.2        # rad/s^2
USE_TEB = True                     # True: TEB 컨트롤러, False: DWB
NAV_TIMEOUT_SEC = 120.0            # 한 목표당 최대 주행 시간. 넘으면 취소
CMD_VEL_TOPIC = '/controller/cmd_vel'   # 정지 명령을 보낼 바퀴 토픽

# --- depth 카메라 장애물 회피 (라이다가 못 보는 낮은 물체용, nav 실행 시 Nav2에 추가) ---
USE_DEPTH_OBSTACLES = True         # False면 제조사 기본처럼 라이다만 사용
DEPTH_TOPIC = '/depth_cam/depth/image_raw'
DEPTH_INFO_TOPIC = '/depth_cam/depth/camera_info'
DEPTH_OBS_TOPIC = '/jubjub/depth_obstacles'   # 줄인 depth 점을 내보내는 토픽
DEPTH_OBS_STRIDE = 8               # depth 이미지에서 몇 칸마다 한 점씩 쓸지 (클수록 가벼움)
DEPTH_OBS_RATE_HZ = 5.0            # 초당 몇 번 내보낼지
DEPTH_MIN_MM = 150                 # 이보다 가까운 depth 값은 무시 (센서 잡음)
DEPTH_OBS_MIN_HEIGHT = 0.06        # 바닥에서 이보다 낮은 점은 무시[m] (바닥 오인식 방지)
DEPTH_OBS_MAX_HEIGHT = 0.60        # 이보다 높은 점은 무시[m]
DEPTH_OBS_MAX_RANGE = 2.0          # 이보다 먼 점은 무시[m]

# =====================================================================
# ▲▲▲ 설정 끝 ▲▲▲
# =====================================================================

import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import time


# ---------------------------------------------------------------------
# ROS 없이도 테스트할 수 있는 계산 함수
# ---------------------------------------------------------------------

def map_folder(map_name, map_dir=MAP_DIR):
    return Path(map_dir).expanduser() / map_name


def load_points(map_name, map_dir=MAP_DIR):
    path = map_folder(map_name, map_dir) / POINTS_FILE
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    return {name: tuple(float(v) for v in xyz) for name, xyz in data.items()}


def save_point(map_name, name, pose, map_dir=MAP_DIR):
    folder = map_folder(map_name, map_dir)
    if not (folder / 'map.yaml').exists():
        raise ValueError(f'지도가 없습니다: {folder / "map.yaml"}')
    points = load_points(map_name, map_dir)
    points[name] = tuple(round(float(v), 3) for v in pose)
    (folder / POINTS_FILE).write_text(json.dumps(points, ensure_ascii=False, indent=2), encoding='utf-8')
    return points


def pose_close(a, b, dist=START_TOLERANCE_M, yaw_deg=START_TOLERANCE_DEG):
    """두 (x, y, yaw_deg) 자세가 허용 오차 안인지. yaw는 -180~180 경계를 넘어도 비교."""
    dyaw = (a[2] - b[2] + 180.0) % 360.0 - 180.0
    return math.hypot(a[0] - b[0], a[1] - b[1]) <= dist and abs(dyaw) <= yaw_deg


def resolve_start(points):
    return points.get('start', START_POSE)


def resolve_route(points, route=None):
    route = list(route if route else PATROL_ROUTE)
    if not route:
        route = [name for name in points if name != 'start']
    if not route:
        raise ValueError('순찰 지점이 없습니다. 먼저 mark 하세요.')
    missing = [name for name in route if name not in points]
    if missing:
        raise ValueError(f'points.json에 없는 지점: {missing}. 먼저 mark 하세요.')
    return route


def patch_nav2_params(params):
    """nav2_params.yaml 딕셔너리에 상단 속도·시작 좌표·depth 장애물 설정을 덮어쓴다."""
    vs = params['velocity_smoother']['ros__parameters']
    vs['max_velocity'] = [NAV_MAX_LINEAR, 0.0, NAV_MAX_ANGULAR]
    vs['min_velocity'] = [-NAV_MAX_LINEAR, 0.0, -NAV_MAX_ANGULAR]
    vs['max_accel'] = [NAV_MAX_ACCEL_LINEAR, 0.0, NAV_MAX_ACCEL_ANGULAR]
    vs['max_decel'] = [-NAV_MAX_ACCEL_LINEAR, 0.0, -NAV_MAX_ACCEL_ANGULAR]
    amcl = params['amcl']['ros__parameters']
    amcl['set_initial_pose'] = True
    amcl['initial_pose'] = {'x': float(START_POSE[0]), 'y': float(START_POSE[1]),
                            'z': 0.0, 'yaw': math.radians(START_POSE[2])}
    if USE_DEPTH_OBSTACLES:
        # 라이다(scan) 옆에 depth 점(depth)을 장애물 센서로 추가. local/global costmap 둘 다.
        local = params['local_costmap']['local_costmap']['ros__parameters']['voxel_layer']
        glob = params['global_costmap']['global_costmap']['ros__parameters']['obstacle_layer']
        for layer in (local, glob):
            layer['observation_sources'] = 'scan depth'
            layer['depth'] = depth_observation_source()
    return params


def depth_observation_source():
    return {
        'topic': DEPTH_OBS_TOPIC,
        'data_type': 'PointCloud2',
        'marking': True,
        'clearing': True,
        'min_obstacle_height': DEPTH_OBS_MIN_HEIGHT,
        'max_obstacle_height': DEPTH_OBS_MAX_HEIGHT,
        'obstacle_max_range': DEPTH_OBS_MAX_RANGE,
        'obstacle_min_range': 0.0,
        'raytrace_max_range': DEPTH_OBS_MAX_RANGE + 0.5,
        'raytrace_min_range': 0.0,
        'expected_update_rate': 0.0,
    }


def depth_to_points(depth_mm, fx, fy, cx, cy, stride=DEPTH_OBS_STRIDE,
                    min_mm=DEPTH_MIN_MM, max_m=DEPTH_OBS_MAX_RANGE):
    """depth 이미지(mm) → stride 칸마다 한 점씩 카메라 좌표 (N, 3) [m]. 무효 값은 버린다.
    track_and_grab.py의 depth_pixel_to_camera 공식과 같다."""
    import numpy as np
    h, w = depth_mm.shape[:2]
    vs, us = np.mgrid[0:h:stride, 0:w:stride]
    z = depth_mm[0:h:stride, 0:w:stride].astype(np.float32) / 1000.0
    ok = (z > min_mm / 1000.0) & (z < max_m)
    z, us, vs = z[ok], us[ok], vs[ok]
    x = (us - cx) * z / fx
    y = (vs - cy) * z / fy
    return np.stack([x, y, z], axis=1).astype(np.float32)


# ---------------------------------------------------------------------
# 실행 환경
# ---------------------------------------------------------------------

def require_robot_environment():
    if sys.platform != 'linux' or os.environ.get('ROS_DISTRO') != 'humble':
        raise ValueError('로봇 Ubuntu에서 source /opt/ros/humble/setup.zsh 후 실행하세요.')


def robot_namespace():
    name = os.environ.get('HOST', '/')
    return '' if name in ('', '/') else name


def package_path(name, src_folder):
    # 예제 launch 파일과 같은 규칙: need_compile=True면 install, 아니면 src 경로
    if os.environ.get('need_compile') == 'True':
        from ament_index_python.packages import get_package_share_directory
        return get_package_share_directory(name)
    return f'/home/ubuntu/ros2_ws/src/{src_folder}'


# ---------------------------------------------------------------------
# nav: 지도 + AMCL + Nav2 + 센서(라이다·카메라) 실행
# (navigation.launch.py와 같은 구성, 지도 경로·속도·장애물 센서만 바꿈)
# ---------------------------------------------------------------------

def run_nav(map_name, no_rviz):
    import yaml
    from launch import LaunchDescription, LaunchService
    from launch.actions import GroupAction, IncludeLaunchDescription, TimerAction, ExecuteProcess
    from launch.launch_description_sources import PythonLaunchDescriptionSource
    from launch_ros.actions import PushRosNamespace

    map_yaml = map_folder(map_name) / 'map.yaml'
    if not map_yaml.exists():
        raise ValueError(f'지도가 없습니다: {map_yaml}')
    slam_path = package_path('slam', 'slam')
    nav_path = package_path('navigation', 'navigation')
    robot_name = os.environ.get('HOST', '/')
    master_name = os.environ.get('MASTER', '/')

    params = yaml.safe_load(Path(nav_path, 'config', 'nav2_params.yaml').read_text(encoding='utf-8'))
    tmp = tempfile.NamedTemporaryFile('w', suffix='_nav2_params.yaml', delete=False, encoding='utf-8')
    yaml.safe_dump(patch_nav2_params(params), tmp)
    tmp.close()

    base_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(slam_path, 'launch/include/robot.launch.py')),
        launch_arguments={'sim': 'false', 'master_name': master_name, 'robot_name': robot_name}.items())
    navigation_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(nav_path, 'launch/include/bringup.launch.py')),
        launch_arguments={
            'use_sim_time': 'false',
            'map': str(map_yaml),
            'params_file': tmp.name,
            'namespace': robot_name,
            'use_namespace': 'true' if robot_name != '/' else 'false',
            'autostart': 'true',
            'use_teb': 'true' if USE_TEB else 'false',
        }.items())

    actions = [GroupAction(actions=[
        PushRosNamespace(robot_name),
        base_launch,
        TimerAction(period=10.0, actions=[navigation_launch]),  # 예제와 같이 센서가 뜰 때까지 대기
    ])]
    if USE_DEPTH_OBSTACLES:
        # 이 파일의 depth-obstacles 명령을 같이 실행 (depth 점을 줄여서 Nav2로 보냄)
        actions.append(TimerAction(period=8.0, actions=[ExecuteProcess(
            cmd=[sys.executable, os.path.abspath(__file__), 'depth-obstacles'], output='screen')]))
    if not no_rviz:
        actions.append(ExecuteProcess(cmd=['rviz2', '-d', os.path.join(nav_path, 'rviz/navigation.rviz')]))

    print(f'지도: {map_yaml}\nNav2 속도 상한: {NAV_MAX_LINEAR} m/s, {NAV_MAX_ANGULAR} rad/s', flush=True)
    print(f'장애물 센서: 라이다{" + depth 카메라" if USE_DEPTH_OBSTACLES else ""}', flush=True)
    print('다른 터미널에서: python3 jubjub_autonav.py start → go / mark → patrol', flush=True)
    ls = LaunchService()
    ls.include_launch_description(LaunchDescription(actions))
    try:
        return ls.run()
    finally:
        os.unlink(tmp.name)


# ---------------------------------------------------------------------
# depth-obstacles: depth 이미지를 가볍게 줄여 Nav2 장애물 센서로 보내는 노드 (nav가 같이 실행)
# ---------------------------------------------------------------------

def run_depth_obstacles():
    require_robot_environment()
    import numpy as np
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import Image, CameraInfo
    from sensor_msgs_py import point_cloud2

    class DepthObstacleNode(Node):
        def __init__(self):
            super().__init__('jubjub_depth_obstacles', namespace=robot_namespace())
            self.depth_msg = None
            self.info = None
            self.create_subscription(Image, DEPTH_TOPIC, self.on_depth, qos_profile_sensor_data)
            self.create_subscription(CameraInfo, DEPTH_INFO_TOPIC, self.on_info, qos_profile_sensor_data)
            self.pub = self.create_publisher(point_cloud2.PointCloud2, DEPTH_OBS_TOPIC, 1)
            self.create_timer(1.0 / DEPTH_OBS_RATE_HZ, self.tick)
            self.get_logger().info(f'depth 장애물 → {DEPTH_OBS_TOPIC} ({DEPTH_OBS_RATE_HZ} Hz, {DEPTH_OBS_STRIDE}칸 간격)')

        def on_depth(self, msg):
            self.depth_msg = msg

        def on_info(self, msg):
            self.info = msg

        def tick(self):
            msg, info = self.depth_msg, self.info
            if msg is None or info is None:
                return
            self.depth_msg = None
            depth = np.ndarray(shape=(msg.height, msg.width), dtype=np.uint16, buffer=msg.data)
            sx, sy = msg.width / info.width, msg.height / info.height   # 해상도가 다르면 맞추기
            k = info.k
            pts = depth_to_points(depth, k[0] * sx, k[4] * sy, k[2] * sx, k[5] * sy)
            self.pub.publish(point_cloud2.create_cloud_xyz32(msg.header, pts.tolist()))

    rclpy.init()
    node = DepthObstacleNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
    return 0


# ---------------------------------------------------------------------
# ROS 노드: 위치(amcl_pose) 받기, 정지 명령
# ---------------------------------------------------------------------

def make_ros_parts():
    """ROS 모듈은 로봇에서만 import한다."""
    import rclpy
    from rclpy.executors import MultiThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy, HistoryPolicy
    from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped, Twist
    from sdk import common
    from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult

    class AutoNavNode(Node):
        def __init__(self):
            super().__init__('jubjub_autonav', namespace=robot_namespace())
            self.lock = threading.Lock()
            self.robot_pose = None           # (x, y, yaw_deg) map 기준
            amcl_qos = QoSProfile(durability=DurabilityPolicy.TRANSIENT_LOCAL,
                                  reliability=ReliabilityPolicy.RELIABLE,
                                  history=HistoryPolicy.KEEP_LAST, depth=1)
            self.create_subscription(PoseWithCovarianceStamped, 'amcl_pose', self.amcl_callback, amcl_qos)
            self.cmd_pub = self.create_publisher(Twist, CMD_VEL_TOPIC, 1)

        def amcl_callback(self, msg):
            p = msg.pose.pose
            _, _, yaw = common.qua2rpy(p.orientation)  # 라디안
            with self.lock:
                self.robot_pose = (p.position.x, p.position.y, math.degrees(yaw))

        def pose(self):
            with self.lock:
                return self.robot_pose

        def stop(self):
            self.cmd_pub.publish(Twist())

    def make_pose(navigator, xyz_deg):
        x, y, yaw_deg = xyz_deg
        pose = PoseStamped()
        pose.header.frame_id = MAP_FRAME
        pose.header.stamp = navigator.get_clock().now().to_msg()
        pose.pose.position.x = float(x)
        pose.pose.position.y = float(y)
        pose.pose.orientation = common.rpy2qua(0.0, 0.0, math.radians(yaw_deg))
        return pose

    return {
        'rclpy': rclpy, 'MultiThreadedExecutor': MultiThreadedExecutor, 'AutoNavNode': AutoNavNode,
        'BasicNavigator': BasicNavigator, 'TaskResult': TaskResult, 'make_pose': make_pose,
    }


class Session:
    """노드는 백그라운드 스레드에서 spin, BasicNavigator는 메인 스레드에서 사용 (navigation_transport.py 구조)."""

    def __init__(self, with_nav=True):
        require_robot_environment()
        self.r = make_ros_parts()
        self.r['rclpy'].init()
        self.node = self.r['AutoNavNode']()
        self.executor = self.r['MultiThreadedExecutor']()
        self.executor.add_node(self.node)
        self.spin_thread = threading.Thread(target=self.executor.spin, daemon=True)
        self.spin_thread.start()
        self.navigator = self.r['BasicNavigator'](namespace=robot_namespace()) if with_nav else None

    def close(self):
        # 스핀 스레드를 먼저 멈추고 노드를 정리한다 (순서가 바뀌면 종료 때 core dump가 났다).
        self.node.stop()
        self.executor.shutdown(timeout_sec=2.0)
        self.spin_thread.join(timeout=2.0)
        if self.navigator:
            self.navigator.destroy_node()
        self.node.destroy_node()
        if self.r['rclpy'].ok():
            self.r['rclpy'].shutdown()

    def wait_pose(self, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            pose = self.node.pose()
            if pose:
                return pose
            time.sleep(0.1)
        raise RuntimeError('amcl_pose가 없습니다. nav 명령이 실행 중인지 확인하세요.')

    def wait_nav2(self):
        # waitUntilNav2Active()는 위치가 아직 없으면 (0,0) 초기 위치를 다시 보내므로,
        # amcl_pose를 먼저 받아 initial_pose_received를 채운 뒤 호출한다.
        self.wait_pose()
        end = time.time() + 5.0
        while not self.navigator.initial_pose_received and time.time() < end:
            self.r['rclpy'].spin_once(self.navigator, timeout_sec=0.2)
        self.navigator.waitUntilNav2Active()

    def drive_to(self, xyz_deg):
        """navigation_transport.py의 goToPose 루프. 'succeeded' / 'canceled' / 'failed' 반환."""
        nav = self.navigator
        nav.goToPose(self.r['make_pose'](nav, xyz_deg))
        start = time.time()
        i = 0
        timed_out = False
        while not nav.isTaskComplete():
            i += 1
            feedback = nav.getFeedback()
            if feedback and i % 20 == 0:
                print(f'  남은 거리 {feedback.distance_remaining:.2f} m', flush=True)
            if not timed_out and time.time() - start > NAV_TIMEOUT_SEC:
                timed_out = True
                nav.cancelTask()
                print('  시간 초과로 취소', flush=True)
            time.sleep(0.05)
        result = nav.getResult()
        TaskResult = self.r['TaskResult']
        if result == TaskResult.SUCCEEDED:
            return 'succeeded'
        return 'canceled' if result == TaskResult.CANCELED else 'failed'


# ---------------------------------------------------------------------
# 명령
# ---------------------------------------------------------------------

def cmd_start(args):
    points = load_points(args.map)
    if args.x is not None:
        pose = (args.x, args.y, args.yaw)
    else:
        pose = resolve_start(points)
    s = Session()
    try:
        # 한 번만 보내면 AMCL과 연결되기 전에 사라질 수 있어서, 위치가 실제로 바뀔 때까지 다시 보낸다.
        current = None
        for _ in range(START_RETRY):
            s.navigator.setInitialPose(s.r['make_pose'](s.navigator, pose))
            time.sleep(1.0)
            current = s.node.pose()
            if current and pose_close(current, pose):
                break
        if not (current and pose_close(current, pose)):
            raise RuntimeError(f'AMCL이 시작 좌표를 받지 않았습니다. 현재 AMCL 위치: {current}')
        print(f'시작 좌표 설정: {pose}. 현재 AMCL 위치: ({current[0]:.2f}, {current[1]:.2f}, {current[2]:.0f}°)', flush=True)
        print('RViz의 2D Pose Estimate로 지정해도 같은 효과입니다.', flush=True)
    finally:
        s.close()


def cmd_mark(args):
    if args.x is not None:
        pose = (args.x, args.y, args.yaw)
    else:
        s = Session(with_nav=False)
        try:
            pose = s.wait_pose()
        finally:
            s.close()
    points = save_point(args.map, args.name, pose)
    print(f'{args.name} = ({pose[0]:.3f}, {pose[1]:.3f}, {pose[2]:.1f}°) 저장. 전체: {list(points)}')


def cmd_points(args):
    points = load_points(args.map)
    if not points:
        print('저장된 지점이 없습니다.')
    for name, (x, y, yaw) in points.items():
        print(f'{name:>10}: x={x:.3f} y={y:.3f} yaw={yaw:.1f}°')


def cmd_go(args):
    points = load_points(args.map)
    if args.x is not None:
        goal = (args.x, args.y, args.yaw)
    elif args.name in points:
        goal = points[args.name]
    else:
        raise ValueError(f'지점 {args.name!r}이 없습니다. points 명령으로 확인하세요.')
    s = Session()
    try:
        s.wait_nav2()
        print(f'이동: {goal}', flush=True)
        print('결과:', s.drive_to(goal))
    except KeyboardInterrupt:
        s.navigator.cancelTask()
        print('취소했습니다.')
    finally:
        s.close()


def cmd_patrol(args):
    points = load_points(args.map)
    route = resolve_route(points, args.route.split(',') if args.route else None)
    s = Session()
    try:
        s.wait_nav2()
        for lap in range(args.laps):
            print(f'=== 순찰 {lap + 1}/{args.laps}: {route}', flush=True)
            for name in route:
                print(f'→ {name} {points[name]}', flush=True)
                result = s.drive_to(points[name])
                print(f'  {name}: {result}', flush=True)
                if result == 'succeeded':
                    time.sleep(WAYPOINT_PAUSE_SEC)
        if RETURN_TO_START:
            print('시작 좌표로 복귀', flush=True)
            print('  start:', s.drive_to(resolve_start(points)), flush=True)
    except KeyboardInterrupt:
        s.navigator.cancelTask()
        print('취소했습니다.')
    finally:
        s.close()


def cmd_check(_args):
    require_robot_environment()
    import importlib.util
    for module in ['nav2_simple_commander', 'sdk', 'sensor_msgs_py', 'numpy', 'yaml']:
        print(f'{module:>24}: {"OK" if importlib.util.find_spec(module) else "없음"}')
    folder = map_folder(DEFAULT_MAP)
    print(f'{"지도 " + DEFAULT_MAP:>24}: {"OK" if (folder / "map.yaml").exists() else "없음 " + str(folder)}')


def build_parser():
    parser = argparse.ArgumentParser(description='줍줍 자율주행 (주행만): SLAM 지도 위 이동·순찰, 장애물 회피')
    subs = parser.add_subparsers(dest='command', required=True)

    def with_map(p):
        p.add_argument('--map', default=DEFAULT_MAP, help='MAP_DIR 안의 지도 이름')
        return p

    def with_xyz(p):
        p.add_argument('--x', type=float)
        p.add_argument('--y', type=float, default=0.0)
        p.add_argument('--yaw', type=float, default=0.0, help='도(deg)')
        return p

    subs.add_parser('check', help='패키지·지도 확인')
    nav = with_map(subs.add_parser('nav', help='지도+AMCL+Nav2+센서 실행 (계속 켜 둠)'))
    nav.add_argument('--no-rviz', action='store_true', help='SSH 터미널에서는 붙이기')
    with_xyz(with_map(subs.add_parser('start', help='시작 좌표 지정 (기본: points의 start 또는 START_POSE)')))
    mark = with_xyz(with_map(subs.add_parser('mark', help='현재 위치(또는 --x)를 이름으로 저장')))
    mark.add_argument('name')
    with_map(subs.add_parser('points', help='저장된 지점 보기'))
    go = with_xyz(with_map(subs.add_parser('go', help='지점 하나로 이동')))
    go.add_argument('name', nargs='?')
    patrol = with_map(subs.add_parser('patrol', help='저장한 지점 순서대로 순찰'))
    patrol.add_argument('--route', help='쉼표로 구분한 지점 순서. 없으면 PATROL_ROUTE')
    patrol.add_argument('--laps', type=int, default=PATROL_LAPS)
    subs.add_parser('depth-obstacles', help='depth 점을 줄여 Nav2 장애물로 보내기 (nav가 자동 실행)')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    handlers = {'check': cmd_check, 'start': cmd_start, 'mark': cmd_mark, 'points': cmd_points,
                'go': cmd_go, 'patrol': cmd_patrol,
                'depth-obstacles': lambda a: run_depth_obstacles(),
                'nav': lambda a: run_nav(a.map, a.no_rviz)}
    try:
        return handlers[args.command](args) or 0
    except (ValueError, RuntimeError) as error:
        print(f'오류: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
