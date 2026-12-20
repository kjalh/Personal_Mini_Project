# 줍줍 순찰 로봇 (단일 파일 버전): 라이다 감시·Nav2·초기 위치·복도 순찰·서버 연동을 창 1개로 실행한다.
# 실행 (로봇):
#   export ROBOT_SERVER_URL=... ROBOT_ID=... ROBOT_TOKEN=...
#   python3 re_patrol.py

import math
import os
import signal
import subprocess
import time
import traceback

import numpy as np
import rclpy
from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult
from nav_msgs.msg import OccupancyGrid, Path
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rclpy.signals import SignalHandlerOptions
from rclpy.time import Time
from sensor_msgs.msg import CompressedImage, LaserScan
from std_msgs.msg import UInt16
from tf2_ros import Buffer, TransformException, TransformListener

from server import Server

# ===== 설정 =====
MAP = '/home/ubuntu/jubjub-maps/room_04/map.yaml'
NAV2_LOG = '/home/ubuntu/nav2.log'
STEP = 0.5            # 직선 위 경유점 간격(m)
TURN_FIRST = 60       # 이 각도(도) 초과 시 제자리 회전 먼저
LAPS = 1              # 순찰 바퀴 수 (point_arrived는 첫 바퀴만 전송)
SPEED = 0.2           # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0      # 최대 회전 속도 (rad/s)
MIN_VOLT = 10.0       # 배터리 하한(V)
MAX_AGE = 5.0         # 위치(TF)·배터리 유효 시간(초)
LIDAR_TIMEOUT = 2.0   # /scan_raw, /scan 끊김 판정(초)
LIDAR_RESTART = 10.0  # 라이다 드라이버 재시작 유예·쿨다운(초)
CAMERA_TIMEOUT = 5.0  # 카메라 JPEG 끊김 판정(초)
STOP_WAIT = 10.0      # 주행 취소 확인 대기(초)
TRAIL_STEP = 0.2      # 지나온 경로 점 간격(m)
SENSOR_WAIT = 15.0    # 센서 끊김 시 제자리 대기(초)
WALL = 0.5            # 복도 찾기: 벽에서 안쪽으로 뺄 여유(m)
NOISE = 1             # 한 줄에 검은 점이 이 개수 이하면 빈 줄로 간주
MIN_GAP = 0.25        # 복도로 볼 최소 빈 폭(m)
SPACE = 0.6           # 복도 간 최소 간격(m)
THICK = 2             # 벽 팽창 칸 수 (벽 틈 누수 방지)
NEAR = 0.3            # 이보다 가까운 경유지는 생략(m)
# ================

NAV2 = ['ros2', 'launch', '/home/ubuntu/ros2_ws/src/navigation/launch/include/bringup.launch.py',
        f'map:={MAP}', 'params_file:=/home/ubuntu/ros2_ws/src/navigation/config/nav2_params.yaml',
        'namespace:=/', 'use_namespace:=false', 'autostart:=true', 'use_teb:=true', 'use_sim_time:=false']
LIDAR_STATES = {(True, True): '정상', (False, False): '드라이버 끊김',
                (True, False): '필터 끊김', (False, True): '이상함'}

sensor = {'volt': 0.0, 'volt_at': -1e9, 'raw': -1e9, 'scan': -1e9, 'camera': -1e9,
          'pose': None, 'map': None, 'lidar_state': None, 'restart': time.monotonic(), 'nav_fault': False}
patrol = {'state': 'idle', 'id': None, 'home': None, 'points': [], 'stop': False, 'corridor': None}
trail = []


# ===== 센서·상태 =====
def on_camera(msg):
    if msg.data and ('jpeg' in msg.format.lower() or 'jpg' in msg.format.lower()):
        sensor['camera'] = time.monotonic()


def check_lidar():   # 0.5초마다 라이다 확인 → 드라이버 끊기면 재시작
    now = time.monotonic()
    raw_ok = now - sensor['raw'] <= LIDAR_TIMEOUT
    scan_ok = now - sensor['scan'] <= LIDAR_TIMEOUT
    state = LIDAR_STATES[raw_ok, scan_ok]
    if state != sensor['lidar_state']:
        print(f'라이다: {sensor["lidar_state"]} → {state}')
        sensor['lidar_state'] = state
    if not raw_ok and os.path.exists('/dev/lidar') and now - sensor['restart'] > LIDAR_RESTART:
        sensor['restart'] = now
        print('라이다 드라이버 다시 켜기')
        subprocess.run(['pkill', '-x', 'sllidar_node'])


rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
nav = BasicNavigator()
tf = Buffer()
tf_listener = TransformListener(tf, nav)
latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
route_pub = nav.create_publisher(Path, '/patrol_route', latched)
trail_pub = nav.create_publisher(Path, '/patrol_trail', latched)
initial_pose_pub = nav.create_publisher(PoseWithCovarianceStamped, '/initialpose', 10)
nav.create_subscription(UInt16, '/ros_robot_controller/battery',
                        lambda m: sensor.update(volt=m.data / 1000, volt_at=time.monotonic()), 10)
nav.create_subscription(LaserScan, '/scan_raw', lambda _: sensor.update(raw=time.monotonic()), qos_profile_sensor_data)
nav.create_subscription(LaserScan, '/scan', lambda _: sensor.update(scan=time.monotonic()), qos_profile_sensor_data)
nav.create_subscription(CompressedImage, '/depth_cam/rgb/image_raw/compressed', on_camera, qos_profile_sensor_data)
nav.create_subscription(OccupancyGrid, '/map', lambda m: sensor.update(map=m), latched)
nav.create_timer(0.5, check_lidar)
server = Server(os.environ['ROBOT_SERVER_URL'], int(os.environ['ROBOT_ID']), os.environ['ROBOT_TOKEN'])


def pose():   # TF map→base_footprint 위치 (x, y, yaw). 없거나 오래됐으면 None
    try:
        t = tf.lookup_transform('map', 'base_footprint', Time())
    except TransformException:
        return None
    s = t.header.stamp
    age = nav.get_clock().now().nanoseconds / 1e9 - (s.sec + s.nanosec / 1e9)
    p, q = t.transform.translation, t.transform.rotation
    yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
    if -0.5 <= age <= MAX_AGE and all(math.isfinite(v) for v in (p.x, p.y, yaw)):
        sensor['pose'] = (p.x, p.y, yaw)
        return sensor['pose']
    return None


def set_initial_pose():   # AMCL에 원점 (0, 0), 0° 초기 위치 알림
    msg = PoseWithCovarianceStamped()
    msg.header.frame_id = 'map'
    msg.pose.pose.orientation.w = 1.0
    msg.pose.covariance[0] = msg.pose.covariance[7] = 0.25
    msg.pose.covariance[35] = 0.07
    initial_pose_pub.publish(msg)


def to_pose(x, y, yaw=0.0):
    p = PoseStamped()
    p.header.frame_id = 'map'
    p.header.stamp = nav.get_clock().now().to_msg()
    p.pose.position.x, p.pose.position.y = float(x), float(y)
    p.pose.orientation.z, p.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
    return p


def path(points):
    msg = Path()
    msg.header.frame_id = 'map'
    msg.poses = [to_pose(x, y) for x, y in points]
    return msg


def volt():
    return sensor['volt'] if time.monotonic() - sensor['volt_at'] <= MAX_AGE else 0.0


def status():
    p, v = pose(), volt()
    if p is None or not 0 < v <= 100:
        return None
    return {'state': patrol['state'], 'patrol_id': patrol['id'],
            'position': {'x': p[0], 'y': p[1], 'yaw': p[2]}, 'battery_voltage': v}


def broken():
    now = time.monotonic()
    checks = {'pose': pose() is None,
              'lidar': now - min(sensor['raw'], sensor['scan']) > LIDAR_TIMEOUT,
              'camera': now - sensor['camera'] > CAMERA_TIMEOUT}
    return [k for k, bad in checks.items() if bad]


def problem(home=False, battery=True):   # 멈춰야 하는 이유. 없으면 None
    if broken():
        return 'sensor'
    if home:
        return None
    if patrol['stop']:
        return 'stop'
    if battery and volt() < MIN_VOLT:
        return 'battery'
    return None


def nav2_ready():
    return not sensor['nav_fault'] and nav.nav_through_poses_client.server_is_ready()


# ===== 명령 처리 =====
def poll():   # ROS 수신, 지나온 경로 기록, 서버 명령 처리
    rclpy.spin_once(nav, timeout_sec=0.1)
    p = pose()
    if p and patrol['state'] in ('working', 'returning'):
        if not trail or math.dist(trail[-1], p[:2]) >= TRAIL_STEP:
            trail.append(p[:2])
            trail_pub.publish(path(trail))
            server.path('patrol_trail', patrol['id'], trail)
    while not server.commands.empty():
        try:
            handle(server.commands.get())
        except Exception:
            traceback.print_exc()


def read_route(d):
    def num(v):
        v = float(v)
        if not math.isfinite(v):
            raise ValueError
        return v
    if type(d['patrol_id']) is not int or d['patrol_id'] <= 0:
        raise ValueError
    points = sorted((p['seq'], num(p['x']), num(p['y'])) for p in d['points'])
    if len({seq for seq, _, _ in points}) != len(points):
        raise ValueError
    return (num(d['home']['x']), num(d['home']['y'])), points


def handle(c):
    d = c['data']
    if c['type'] == 'patrol_stop':
        if patrol['id'] is None or d.get('patrol_id') != patrol['id']:
            return server.ack(c, False, 'no_active_patrol')
        patrol['stop'] = True
        return server.ack(c, True)
    if patrol['state'] != 'idle':
        return server.ack(c, False, 'already_working')
    if not nav2_ready():
        return server.ack(c, False, 'navigation_not_ready')
    if problem():
        return server.ack(c, False, 'map_pose_lidar_or_battery_not_ready')
    try:
        home, points = read_route(d)
    except (KeyError, TypeError, ValueError):
        return server.ack(c, False, 'invalid_patrol_route')
    if server.ack(c, True):
        begin(d['patrol_id'], home, points)


# ===== 복도 찾기 =====
def runs(empty, lo, res):   # True 연속 구간 → [(시작 m, 끝 m), ...]
    d = np.diff(np.r_[0, np.asarray(empty, int), 0])
    starts, ends = np.where(d == 1)[0].tolist(), np.where(d == -1)[0].tolist()
    return [(lo + s * res, lo + (e - 1) * res) for s, e in zip(starts, ends)]


def find_corridor(sx, sy):   # 지도 → (통로 x, 반폭, 왼쪽 복도들, 오른쪽 복도들). 실패 시 None
    msg = sensor['map']
    if msg is None:
        return None
    try:
        res = msg.info.resolution
        ox, oy = msg.info.origin.position.x, msg.info.origin.position.y
        occ = np.array(msg.data).reshape(msg.info.height, msg.info.width) > 50

        wall = occ.copy()
        for _ in range(THICK):
            wall[1:] |= wall[:-1].copy(); wall[:-1] |= wall[1:].copy()
            wall[:, 1:] |= wall[:, :-1].copy(); wall[:, :-1] |= wall[:, 1:].copy()
        free = ~wall

        room = np.zeros_like(free)
        room[int((sy - oy) / res), int((sx - ox) / res)] = True
        while True:
            grow = room.copy()
            grow[1:] |= room[:-1]; grow[:-1] |= room[1:]
            grow[:, 1:] |= room[:, :-1]; grow[:, :-1] |= room[:, 1:]
            grow &= free
            if (grow == room).all():
                break
            room = grow

        rows = np.where(room.sum(axis=1) > room.sum(axis=1).max() / 2)[0]
        cols = np.where(room.sum(axis=0) > room.sum(axis=0).max() / 2)[0]
        m = int(WALL / res)
        r0, r1, c0, c1 = rows.min() + m, rows.max() - m, cols.min() + m, cols.max() - m
        x0, y0 = ox + c0 * res, oy + r0 * res
        box = occ[r0:r1 + 1, c0:c1 + 1]

        a, b = max(runs(box.sum(axis=0) <= NOISE, x0, res), key=lambda g: g[1] - g[0])
        mid = (a + b) / 2
        cm = int((mid - x0) / res)
        left, right = [], []
        for part, lanes in ((box[:, :cm], left), (box[:, cm:], right)):
            for lo, hi in runs(part.sum(axis=1) <= NOISE, y0, res):
                y = (lo + hi) / 2
                if hi - lo >= MIN_GAP and (not lanes or y - lanes[-1] >= SPACE):
                    lanes.append(y)
        return mid, (b - a) / 2, left, right
    except (ValueError, IndexError):
        return None


def corridor_route(a, b):   # a → b 경유지 목록 [..., b]
    found = patrol['corridor']
    if found is None:
        return [b]
    mid, half, left, right = found

    def lane(p):
        if abs(p[0] - mid) <= half:
            return p[1]
        side = left if p[0] < mid else right
        return min(side, key=lambda v: abs(v - p[1]), default=p[1])

    ya, yb = lane(a), lane(b)
    way = [(a[0], ya), (b[0], yb)] if abs(ya - yb) < SPACE / 2 else [(a[0], ya), (mid, ya), (mid, yb), (b[0], yb)]
    out = []
    for p in way:
        if math.dist(p, out[-1] if out else a) > NEAR and math.dist(p, b) > NEAR:
            out.append(p)
    return out + [b]


# ===== 주행·순찰 =====
def begin(pid, home, points):
    here = sensor['pose'][:2]
    found = find_corridor(*here)
    print('복도를 못 찾음 → 곧게 감' if found is None else f'가운데 통로 x = {found[0]:.2f}')
    patrol.update(state='working', id=pid, home=home, points=points, stop=False, corridor=found)
    route = [here]
    for b in [(x, y) for _, x, y in points] + [home]:
        route += corridor_route(route[-1], b)
    route_pub.publish(path(route))
    server.path('patrol_route', pid, route)
    trail.clear()
    trail_pub.publish(path(trail))
    print(f'순찰 {pid} 시작: 점 {len(points)}개, {LAPS}바퀴')


def stop_task():
    nav.cancelTask()
    end = time.monotonic() + STOP_WAIT
    while not nav.isTaskComplete():
        if time.monotonic() > end:
            raise RuntimeError('Nav2가 멈췄는지 모름. 로봇이 섰는지 직접 확인!')


def wait_task(home):
    while not nav.isTaskComplete():
        poll()
        why = problem(home, battery=False)
        if why:
            stop_task()
            return why
    return 'arrived' if nav.getResult() == TaskResult.SUCCEEDED else 'failed'


def send(goal):   # Nav2 목표 전송. 실패 시 재시작 전까지 Nav2 사용 금지
    try:
        return goal()
    except Exception:
        sensor['nav_fault'] = True
        print('Nav2 목표가 어떻게 됐는지 모름. 로봇이 섰는지 직접 확인!')
        raise


def line(b, home=False):   # 지금 자리에서 b까지 곧게 이동
    why = problem(home, battery=False)
    if why:
        return why
    p = pose()
    if p is None or not nav2_ready() or not nav.isTaskComplete():
        return 'failed'
    x, y, yaw = p
    heading = math.atan2(b[1] - y, b[0] - x)
    turn = (heading - yaw + math.pi) % (2 * math.pi) - math.pi
    if abs(math.degrees(turn)) > TURN_FIRST and send(lambda: nav.spin(spin_dist=turn)):
        why = wait_task(home)
        if why not in ('arrived', 'failed'):
            return why
    n = max(1, int(math.dist((x, y), b) / STEP))
    poses = [to_pose(x + (b[0] - x) * k / n, y + (b[1] - y) * k / n, heading) for k in range(1, n + 1)]
    if not send(lambda: nav.goThroughPoses(poses)):
        return 'failed'
    return wait_task(home)


def go(b, home=False):   # b까지 복도를 따라 이동 (센서 끊김 시 SENSOR_WAIT초 대기 후 재출발)
    while True:
        why = problem(home)
        if not why:
            x, y, _ = pose() or sensor['pose']
            for w in corridor_route((x, y), b):
                why = line(w, home)
                if why != 'arrived':
                    break
        if why != 'sensor':
            return why
        print('센서 끊김, 기다리는 중:', ', '.join(broken()))
        end = time.monotonic() + SENSOR_WAIT
        while time.monotonic() < end:
            poll()
            if not broken():
                print('센서 돌아옴, 다시 출발')
                break
        else:
            return 'sensor'


def run_patrol():
    try:
        for lap in range(LAPS):
            for seq, x, y in patrol['points']:
                result = go((x, y))
                if result == 'sensor':
                    return halt('device_failure')
                if result in ('stop', 'battery'):
                    return go_home('stopped' if result == 'stop' else 'aborted')
                print(f'점 {seq} 도착' if result == 'arrived' else f'점 {seq} ({x:.2f}, {y:.2f}) 못 감')
                if lap == 0:
                    data = {'patrol_id': patrol['id'], 'seq': seq, 'result': 'arrived'}
                    if result == 'failed':
                        data.update(result='skipped', reason='navigation_failed')
                    server.event('point_arrived', data)
            print(f'{lap + 1}바퀴 끝')
        go_home('completed')
    except Exception:
        traceback.print_exc()
        if patrol['state'] == 'working' and nav2_ready():
            try:
                return go_home('aborted')
            except Exception:
                traceback.print_exc()
        halt('device_failure', 'Patrol failed')


def go_home(end):
    patrol['state'] = 'returning'
    print('집으로 감:', end)
    for _ in range(2):
        result = go(patrol['home'], home=True)
        if result == 'arrived':
            server.event('patrol_end', {'patrol_id': patrol['id'], 'result': end})
            print('집 도착, 순찰 끝')
            return reset('idle')
        if result == 'sensor':
            return halt('device_failure')
    halt('return_failed', 'Navigation to home failed twice')


def halt(code, detail=None):
    detail = detail or 'No data: ' + ', '.join(broken())
    x, y, _ = sensor['pose']
    server.event('error', {'code': code, 'patrol_id': patrol['id'], 'action': 'stopped',
                           'position': {'x': x, 'y': y}, 'detail': detail})
    print('정지:', code, detail)
    reset('error')


def reset(state):
    patrol.update(state=state, id=None, home=None, points=[], stop=False, corridor=None)


# ===== 실행 =====
def main():
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, signal.default_int_handler)

    nav2 = None
    time.sleep(3)   # 다른 노드가 보일 때까지 잠깐 대기
    if 'bt_navigator' in nav.get_node_names():
        print('이미 켜진 Nav2를 씀')
    else:
        print('Nav2 켜는 중... (출력:', NAV2_LOG + ')')
        with open(NAV2_LOG, 'w') as log:
            nav2 = subprocess.Popen(NAV2, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

    try:
        print('위치, 배터리, Nav2 기다리는 중...')
        init_at = time.monotonic()
        while not (nav2_ready() and status()):
            rclpy.spin_once(nav, timeout_sec=0.2)
            if pose() is None and time.monotonic() - init_at >= 1.0:
                set_initial_pose()
                init_at = time.monotonic()
        speed = subprocess.run(['ros2', 'param', 'set', '/velocity_smoother', 'max_velocity', f'[{SPEED}, 0.0, {TURN_SPEED}]'])
        if speed.returncode != 0:
            print('속도를 못 바꿈. Nav2 설정 속도로 간다')
        server.start(status)
        print('준비 끝. 서버 명령 기다리는 중')
        while True:
            poll()
            if patrol['state'] == 'working':
                run_patrol()
    except KeyboardInterrupt:
        print('중단')
    finally:
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)
        server.status = lambda: None
        try:
            if not nav.isTaskComplete():
                stop_task()
        except Exception as e:
            print('멈췄는지 확인 못 함. 로봇이 섰는지 직접 확인!', repr(e))
        nav.destroy_node()
        if nav2:
            print('Nav2 끄는 중...')
            nav2.send_signal(signal.SIGINT)
            nav2.wait()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
