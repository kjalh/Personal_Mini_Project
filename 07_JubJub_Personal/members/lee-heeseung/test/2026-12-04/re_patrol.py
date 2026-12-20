# 서버 순찰 주행: 서버가 준 점을 seq 순서대로 복도를 따라 돌고 집(home)으로 온다. 동작은 re_jubjub와 같다.
# 복도는 지도에서 찾는다(12-03 patrol.py의 find_route). 꺾이는 곳까지는 12-03의 face/line 방식으로 곧게 간다.
# 실행 (로봇): export ROBOT_SERVER_URL=... ROBOT_ID=... ROBOT_TOKEN=...   그다음  python3 re_patrol.py
# Nav2가 이미 켜져 있으면 그걸 쓰고, 없으면 이 코드가 켜고 끈다. 앱 자동 실행은 켜 둔 채로 한다.
# 로봇은 원점 테이프 자리에 같은 방향으로 두고 켠다 (Nav2가 처음 위치를 지도 원점으로 잡음).
# 라이다 드라이버가 멈추면 이 코드가 다시 켠다 (re_jubjub의 lidar_watchdog가 하던 일). 따로 켤 것은 없다.
# 갈 경로(/patrol_route)와 지나온 경로(/patrol_trail)는 viewer.html에 보낼 때 서버에도 같이 보낸다 (patrol_route, patrol_trail).

import math
import os
import signal
import subprocess
import time
import traceback

import numpy as np
import rclpy
from rclpy.signals import SignalHandlerOptions
from rclpy.qos import QoSProfile, DurabilityPolicy, qos_profile_sensor_data
from rclpy.time import Time
from geometry_msgs.msg import PoseStamped
from nav_msgs.msg import OccupancyGrid, Path
from sensor_msgs.msg import CompressedImage, LaserScan
from std_msgs.msg import UInt16
from tf2_ros import Buffer, TransformListener, TransformException
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult

from server import Server

# ===== 설정 =====
MAP = '/home/ubuntu/jubjub-maps/room_04/map.yaml'
NAV2_LOG = '/home/ubuntu/nav2.log'   # Nav2 출력은 화면 대신 여기에 쌓인다
STEP = 0.5            # 선 위에 이 간격(m)마다 지나갈 점을 찍는다
TURN_FIRST = 60       # 다음 선이 이 각도(도)보다 옆·뒤면 제자리에서 먼저 돈다
LAPS = 1              # 서버 점들을 몇 바퀴 돌지 (point_arrived는 첫 바퀴만 보냄)
SPEED = 0.2           # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0      # 최대 회전 속도 (rad/s)
MIN_VOLT = 10.0       # 배터리가 이 전압(V)보다 낮으면 출발 안 함, 순찰 중이면 다음 점으로 떠날 때 집으로
MAX_AGE = 5.0         # 위치(TF)나 배터리 값이 이 시간(초)보다 오래되면 모른다고 본다
LIDAR_TIMEOUT = 2.0   # /scan_raw, /scan이 이 시간(초) 안 오면 라이다 고장 (jubjub lidar_watchdog과 같음)
LIDAR_RESTART = 10.0  # /scan_raw가 끊기면 라이다 드라이버를 다시 켠다. 이 코드를 켜거나 다시 켠 뒤 이 시간(초)은 기다린다
CAMERA_TIMEOUT = 5.0  # 카메라 JPEG가 이 시간(초) 안 오면 카메라 고장 (jubjub와 같음)
STOP_WAIT = 10.0      # 가던 길을 취소하면 Nav2가 멈췄다고 답할 때까지 이 시간(초)만큼 기다린다
TRAIL_STEP = 0.2      # 이만큼(m) 움직일 때마다 지나온 경로에 점을 찍는다
SENSOR_WAIT = 15.0    # 센서가 끊기면 이 시간(초) 동안 그 자리에서 기다린다. 돌아오면 가던 점으로 다시 간다
WALL = 0.5            # 복도 찾기: 방 벽에서 이만큼(m) 안쪽만 본다 (여기부터 THICK까지 12-03과 같음)
NOISE = 1             # 한 줄에 검은 점이 이 개수 이하면 빈 줄로 본다 (지도 잡음 무시). 복도를 못 찾으면 올리기
MIN_GAP = 0.25        # 빈 줄이 이 폭(m) 이상 이어져야 복도로 본다
SPACE = 0.6           # 같은 쪽 복도끼리 이보다(m) 가까우면 하나만 남긴다. 두 점의 복도가 이 반보다 가까우면 같은 복도
THICK = 2             # 지도의 벽을 몇 칸(1칸 5cm) 두껍게 볼지 (벽 틈으로 방 밖까지 새는 것 막기)
NEAR = 0.3            # 꺾이는 점이 이보다(m) 가까우면 뺀다 (짧게 가려고 제자리에서 도는 것 막기)
# ================

# 실행방법.md 창 2의 Nav2 켜기 명령과 같다
NAV2 = ['ros2', 'launch', '/home/ubuntu/ros2_ws/src/navigation/launch/include/bringup.launch.py',
        f'map:={MAP}', 'params_file:=/home/ubuntu/ros2_ws/src/navigation/config/nav2_params.yaml',
        'namespace:=/', 'use_namespace:=false', 'autostart:=true', 'use_teb:=true', 'use_sim_time:=false']

sensor = {'volt': 0.0, 'volt_at': 0.0, 'scan_raw': 0.0, 'scan': 0.0, 'camera': 0.0,   # 전압, 마지막으로 받은 시각
          'pose': None, 'restart': time.monotonic(),   # 마지막 위치, 라이다 드라이버를 마지막으로 다시 켠 시각
          'nav_fault': False}   # Nav2에 목표를 보내다 에러가 나면 True → 다시 켤 때까지 Nav2를 안 쓴다
patrol = {'state': 'idle', 'id': None, 'home': None, 'points': [], 'stop': False}  # 지금 순찰 (state는 서버에 보내는 값)
trail = []                                                                          # 지나온 경로 [(x, y), ...]
grid = {}                                                                           # 지도 (map_server가 처음에 한 번 보낸다)
corridor = {}                                                                       # 찾은 복도: 통로 x·반폭, 왼쪽·오른쪽 복도 y. 비면 곧게 간다


def on_camera(msg):   # JPEG 영상이 오면 카메라 정상 (jubjub robot_inputs와 같은 확인)
    fmt = msg.format.lower()
    if msg.data and ('jpeg' in fmt or 'jpg' in fmt):
        sensor['camera'] = time.monotonic()


def check_lidar():   # 타이머가 0.5초마다 부른다: /scan_raw가 끊겼으면 라이다 드라이버를 꺼서 다시 켜지게 한다
    now = time.monotonic()
    stuck = now - sensor['scan_raw'] > LIDAR_TIMEOUT and os.path.exists('/dev/lidar')   # 꽂혀 있는데 스캔이 안 옴
    if stuck and now - sensor['restart'] > LIDAR_RESTART:
        sensor['restart'] = now
        print('라이다 드라이버 다시 켜기')
        subprocess.run(['pkill', '-x', 'sllidar_node'])   # 드라이버만 끄면 다시 켜진다 (나머지 bringup은 그대로)


rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
nav = BasicNavigator()                 # Nav2 조종, 토픽 받기, 경로 보내기를 이 노드 하나로 한다
tf = Buffer()
tf_listener = TransformListener(tf, nav)
latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)   # viewer를 나중에 켜도 받게
route_pub = nav.create_publisher(Path, '/patrol_route', latched)   # 갈 경로
trail_pub = nav.create_publisher(Path, '/patrol_trail', latched)   # 지나온 경로
nav.create_subscription(UInt16, '/ros_robot_controller/battery',
                        lambda m: sensor.update(volt=m.data / 1000, volt_at=time.monotonic()), 10)   # mV → V
nav.create_subscription(LaserScan, '/scan_raw', lambda m: sensor.update(scan_raw=time.monotonic()), qos_profile_sensor_data)
nav.create_subscription(LaserScan, '/scan', lambda m: sensor.update(scan=time.monotonic()), qos_profile_sensor_data)
nav.create_subscription(CompressedImage, '/depth_cam/rgb/image_raw/compressed', on_camera, qos_profile_sensor_data)
nav.create_subscription(OccupancyGrid, '/map', lambda m: grid.update(msg=m), latched)   # 지도는 처음에 한 번만 오므로 지난 것도 받는다
nav.create_timer(0.5, check_lidar)     # Nav2를 기다리는 동안에도 돈다
server = Server(os.environ['ROBOT_SERVER_URL'], int(os.environ['ROBOT_ID']), os.environ['ROBOT_TOKEN'])


def pose():   # 내 위치 (x, y, yaw): TF map→base_footprint. 못 읽거나 MAX_AGE보다 오래됐으면 None (잘 안 되면 /amcl_pose로 바꾸기)
    try:
        t = tf.lookup_transform('map', 'base_footprint', Time())
    except TransformException:
        return None
    s = t.header.stamp
    age = nav.get_clock().now().nanoseconds / 1e9 - (s.sec + s.nanosec / 1e9)   # 몇 초 전 위치인지
    p, q = t.transform.translation, t.transform.rotation
    yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
    if -0.5 <= age <= MAX_AGE and all(math.isfinite(v) for v in (p.x, p.y, yaw)):   # 시계 차이로 0.5초 미래까지는 봐준다
        return p.x, p.y, yaw
    return None


def to_pose(x, y, yaw=0.0):   # 지도 좌표 → PoseStamped (Nav2 목표와 경로 그림에 같이 쓴다)
    p = PoseStamped()
    p.header.frame_id = 'map'
    p.header.stamp = nav.get_clock().now().to_msg()
    p.pose.position.x, p.pose.position.y = float(x), float(y)
    p.pose.orientation.z, p.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
    return p


def path(points):   # [(x, y), ...] → Path (viewer.html이 그린다)
    msg = Path()
    msg.header.frame_id = 'map'
    msg.poses = [to_pose(x, y) for x, y in points]
    return msg


def volt():   # 배터리 전압(V). MAX_AGE 넘게 값이 안 왔으면 모르는 것으로 보고 0
    return sensor['volt'] if time.monotonic() - sensor['volt_at'] <= MAX_AGE else 0.0


def status():   # 서버에 보낼 내 상태 (jubjub와 같은 모양). 위치나 배터리를 모르면 None (그동안 서버에 안 보낸다)
    p, v = pose(), volt()
    if p is None or not 0 < v <= 100:
        return None
    return {'state': patrol['state'], 'patrol_id': patrol['id'],
            'position': {'x': p[0], 'y': p[1], 'yaw': p[2]}, 'battery_voltage': v}


def broken():   # 고장 난 것 목록: 위치, 라이다(/scan_raw·/scan 둘 다), 카메라
    now = time.monotonic()
    checks = {'pose': pose() is None,
              'lidar': now - min(sensor['scan_raw'], sensor['scan']) > LIDAR_TIMEOUT,
              'camera': now - sensor['camera'] > CAMERA_TIMEOUT}
    return [name for name, bad in checks.items() if bad]


def problem(home=False, battery=True):   # 멈춰야 하는 이유. 없으면 None
    if broken():
        return 'sensor'        # 위치·라이다·카메라 고장 → 그 자리에서 정지
    if home:
        return None            # 집에 가는 중에는 서버 정지·배터리는 안 본다
    if patrol['stop']:
        return 'stop'          # 서버가 멈추라고 함 → 집으로
    if battery and volt() < MIN_VOLT:
        return 'battery'       # 배터리 부족 → 집으로 (가는 중에는 안 보고, 점에서 떠날 때 본다)
    return None


def nav2_ready():   # Nav2가 주행 목표를 받을 수 있나 (Nav2가 꺼져 있거나, 목표를 보내다 에러가 났으면 False)
    return not sensor['nav_fault'] and nav.nav_through_poses_client.server_is_ready()


def poll():   # 자주 부른다: ROS 값 받기, 지나온 경로 기록, 서버 명령 처리
    rclpy.spin_once(nav, timeout_sec=0.1)
    p = pose()
    if p:
        sensor['pose'] = p     # 마지막으로 안 위치 (에러 보낼 때 씀)
        moving = patrol['state'] in ('working', 'returning')
        if moving and (not trail or math.dist(trail[-1], p[:2]) >= TRAIL_STEP):
            trail.append(p[:2])
            trail_pub.publish(path(trail))
            server.path('patrol_trail', patrol['id'], trail)   # 서버에도 (viewer.html과 같은 때)
    while not server.commands.empty():
        try:
            handle(server.commands.get())
        except Exception:
            traceback.print_exc()   # 명령 하나가 실패해도 다음 명령은 받는다


def num(v):   # 숫자로 바꾼다. nan, inf면 에러
    v = float(v)
    if not math.isfinite(v):
        raise ValueError
    return v


def read_route(d):   # 서버 데이터 → home (x, y)와 점 [(seq, x, y), ...] (seq 순서). 이상하면 에러
    if type(d['patrol_id']) is not int or d['patrol_id'] <= 0:
        raise ValueError
    points = sorted((p['seq'], num(p['x']), num(p['y'])) for p in d['points'])
    if len({seq for seq, _, _ in points}) != len(points):
        raise ValueError   # seq가 겹침
    return (num(d['home']['x']), num(d['home']['y'])), points


def handle(c):   # 서버 명령 하나를 처리하고 답(ACK)한다. 거절 이유 글은 jubjub와 같다
    d = c['data']
    if c['type'] == 'patrol_stop':
        if patrol['id'] is None or d.get('patrol_id') != patrol['id']:
            return server.ack(c, False, 'no_active_patrol')
        patrol['stop'] = True             # 순찰 쪽이 보고 집으로 간다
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
    if server.ack(c, True):               # ACK를 보낸 뒤에만 출발한다
        begin(d['patrol_id'], home, points)


# True가 이어지는 구간들 → [(시작 m, 끝 m), ...]   (lo: 첫 칸의 좌표, res: 칸 크기)  (12-03과 같음)
def runs(empty, lo, res):
    out, s = [], None
    for k, e in enumerate(list(empty) + [False]):   # 끝에 False를 붙여 마지막 구간도 닫히게
        if e and s is None:
            s = k
        if not e and s is not None:
            out.append((lo + s * res, lo + (k - 1) * res))
            s = None
    return out


# 지도에서 가운데 통로 x, 통로 반폭, 왼쪽·오른쪽 복도 y들을 찾는다 (12-03 find_route에서 4)만 다름. re_jubjub corridor.py와 같음)
def find_route(msg, sx, sy):
    res = msg.info.resolution
    ox, oy = msg.info.origin.position.x, msg.info.origin.position.y
    g = np.array(msg.data).reshape(msg.info.height, msg.info.width)   # g[행=y, 열=x]
    occ = g > 50                                   # 100 = 벽·책상
    wall = occ.copy()
    for _ in range(THICK):                         # 벽을 THICK칸 두껍게 → 벽 틈으로 번져 나가지 않게
        wall[1:] |= wall[:-1].copy()
        wall[:-1] |= wall[1:].copy()
        wall[:, 1:] |= wall[:, :-1].copy()
        wall[:, :-1] |= wall[:, 1:].copy()
    free = ~wall

    # 1) 로봇 자리에서 빈칸을 따라 번져 나가 방 안만 고른다 (벽 밖 잡음 빼기)
    room = np.zeros_like(free)
    room[int((sy - oy) / res), int((sx - ox) / res)] = True
    while True:
        grow = room.copy()
        grow[1:] |= room[:-1]      # 위아래 왼오른 한 칸씩 번짐
        grow[:-1] |= room[1:]
        grow[:, 1:] |= room[:, :-1]
        grow[:, :-1] |= room[:, 1:]
        grow &= free               # 빈칸으로만
        if (grow == room).all():
            break
        room = grow

    # 2) 방이 넓게 걸친 행·열만 남기고, 벽에서 WALL만큼 안쪽 네모를 본다
    rows = np.where(room.sum(axis=1) > room.sum(axis=1).max() / 2)[0]
    cols = np.where(room.sum(axis=0) > room.sum(axis=0).max() / 2)[0]
    m = int(WALL / res)
    r0, r1, c0, c1 = rows.min() + m, rows.max() - m, cols.min() + m, cols.max() - m
    x0, x1, y0 = ox + c0 * res, ox + c1 * res, oy + r0 * res
    box = occ[r0:r1 + 1, c0:c1 + 1]

    # 3) 가운데 통로: 세로로 검은 점이 거의 없는 가장 넓은 구간의 가운데
    a, b = max(runs(box.sum(axis=0) <= NOISE, x0, res), key=lambda gap: gap[1] - gap[0])
    mid = (a + b) / 2
    cm = int((mid - x0) / res)

    # 4) 가로 복도: 통로 양쪽 따로, 가로로 검은 점이 거의 없는 구간의 가운데 y (뒷벽 쪽도 가운데로)
    left, right = [], []
    for part, lanes in ((box[:, :cm], left), (box[:, cm:], right)):
        for lo, hi in runs(part.sum(axis=1) <= NOISE, y0, res):
            y = (lo + hi) / 2
            if hi - lo >= MIN_GAP and (not lanes or y - lanes[-1] >= SPACE):   # 바로 앞 줄과 너무 붙으면 버림
                lanes.append(y)
    return mid, (b - a) / 2, left, right


def find_corridor(x, y):   # 지도에서 가운데 통로와 복도를 찾아 corridor에 넣는다. 못 찾으면 비워 둔다 (→ 곧게 간다)
    corridor.clear()
    try:
        mid, half, left, right = find_route(grid['msg'], x, y)
    except (KeyError, ValueError, IndexError):   # 지도가 아직 없거나 복도를 못 찾음
        print('복도를 못 찾음 → 곧게 감')
        return
    corridor.update(mid=mid, half=half, left=left, right=right)
    print(f'가운데 통로 x = {mid:.2f}')


def corridor_route(a, b):   # a에서 b까지 지나갈 점들 [..., b]: 내 복도 → 가운데 통로 → b 복도 → b
    if not corridor:
        return [b]                                            # 복도를 못 찾음 → 곧게

    def lane(p):   # p가 있는 복도의 y. 가운데 통로 안이면 p의 y 그대로
        if abs(p[0] - corridor['mid']) <= corridor['half']:
            return p[1]
        side = corridor['left'] if p[0] < corridor['mid'] else corridor['right']   # 통로에서 p와 같은 쪽 복도들
        return min(side, key=lambda v: abs(v - p[1]), default=p[1])

    mid, ya, yb = corridor['mid'], lane(a), lane(b)
    if abs(ya - yb) < SPACE / 2:
        way = [(a[0], ya), (b[0], yb)]                        # 같은 복도: 복도 가운데를 따라
    else:
        way = [(a[0], ya), (mid, ya), (mid, yb), (b[0], yb)]  # 내 복도 → 가운데 통로 → b 복도
    out = []
    for p in way:   # 너무 가까운 점은 뺀다
        if math.dist(p, out[-1] if out else a) > NEAR and math.dist(p, b) > NEAR:
            out.append(p)
    return out + [b]


def begin(pid, home, points):   # 순찰 시작: 복도를 찾고, 갈 경로(/patrol_route)를 그리고 서버에도 보내고, 지나온 경로는 지운다
    patrol.update(state='working', id=pid, home=home, points=points, stop=False)
    here = sensor['pose'][:2]
    find_corridor(*here)
    route = [here]
    for b in [(x, y) for _, x, y in points] + [home]:
        route += corridor_route(route[-1], b)
    route_pub.publish(path(route))
    server.path('patrol_route', pid, route)   # 서버에도
    trail.clear()
    trail_pub.publish(path(trail))
    print(f'순찰 {pid} 시작: 점 {len(points)}개, {LAPS}바퀴')


def wait_task(home):   # Nav2 일이 끝날 때까지 기다린다. 멈춰야 하면 취소하고, 멈춘 걸 확인한 뒤 그 이유를 돌려준다
    while not nav.isTaskComplete():
        poll()
        why = problem(home, battery=False)   # 가는 중에는 고장·서버 정지만 본다
        if why:
            stop_task()
            return why
    return 'arrived' if nav.getResult() == TaskResult.SUCCEEDED else 'failed'


def stop_task():   # 가던 길을 취소하고 Nav2가 멈췄다고 답할 때까지 기다린다. STOP_WAIT초 안에 답이 없으면 에러
    nav.cancelTask()
    end = time.monotonic() + STOP_WAIT
    while not nav.isTaskComplete():
        if time.monotonic() > end:
            raise RuntimeError('Nav2가 멈췄는지 모름. 로봇이 섰는지 직접 확인!')


def send(goal):   # Nav2에 목표를 보낸다. 보내다 에러가 나면 목표가 어떻게 됐는지 모르므로 Nav2를 더 안 쓴다 → 집에 안 가고 선다
    try:
        return goal()
    except Exception:
        sensor['nav_fault'] = True
        print('Nav2 목표가 어떻게 됐는지 모름. 로봇이 섰는지 직접 확인!')
        raise


def line(b, home=False):   # 지금 자리에서 b까지 곧게 간다 → 'arrived' / 'failed' / 멈춘 이유
    why = problem(home, battery=False)   # 배터리는 move가 점에서 떠날 때만 본다
    if why:
        return why
    p = pose()
    if p is None or not nav2_ready() or not nav.isTaskComplete():
        return 'failed'          # 방금 위치를 놓쳤거나, Nav2가 꺼졌거나, 아직 안 멈춘 일이 있으면 안 간다
    x, y, yaw = p
    heading = math.atan2(b[1] - y, b[0] - x)                     # 선 방향
    turn = (heading - yaw + math.pi) % (2 * math.pi) - math.pi
    if abs(math.degrees(turn)) > TURN_FIRST and send(lambda: nav.spin(spin_dist=turn)):   # 옆·뒤면 제자리에서 먼저 돈다
        why = wait_task(home)
        if why not in ('arrived', 'failed'):                     # 도는 게 실패해도 그냥 간다
            return why
    n = max(1, int(math.dist((x, y), b) / STEP))
    poses = [to_pose(x + (b[0] - x) * k / n, y + (b[1] - y) * k / n, heading) for k in range(1, n + 1)]
    if not send(lambda: nav.goThroughPoses(poses)):
        return 'failed'
    return wait_task(home)


def go(b, home=False):   # b까지 간다. 센서가 잠깐 끊기면 기다렸다가 다시 간다
    while True:
        result = move(b, home)
        if result != 'sensor' or not wait_sensor():
            return result


def wait_sensor():   # 그 자리에서 센서가 돌아오길 기다린다 → 돌아오면 True
    print('센서 끊김, 기다리는 중:', ', '.join(broken()))
    end = time.monotonic() + SENSOR_WAIT
    while time.monotonic() < end:
        poll()
        if not broken():
            print('센서 돌아옴, 다시 출발')
            return True
    return False


def move(b, home=False):   # 지금 자리에서 b까지 복도를 따라 간다: 꺾이는 점마다 line → 'arrived' / 'failed' / 멈춘 이유
    why = problem(home)                    # 출발 전: 고장·정지·배터리
    if why:
        return why
    x, y, _ = pose() or sensor['pose']    # 지금 위치 (방금 못 읽었으면 마지막으로 안 위치)
    for w in corridor_route((x, y), b):
        result = line(w, home)
        if result != 'arrived':
            return result
    return 'arrived'


def run_patrol():   # 서버 점들을 LAPS바퀴 돌고 집으로
    for lap in range(LAPS):
        for seq, x, y in patrol['points']:
            result = go((x, y))
            if result == 'sensor':
                return halt('device_failure')
            if result in ('stop', 'battery'):
                return go_home('stopped' if result == 'stop' else 'aborted')
            print(f'점 {seq} 도착' if result == 'arrived' else f'점 {seq} ({x:.2f}, {y:.2f}) 못 감')
            if lap == 0:   # point_arrived는 첫 바퀴만 보낸다
                data = {'patrol_id': patrol['id'], 'seq': seq, 'result': 'arrived'}
                if result == 'failed':
                    data.update(result='skipped', reason='navigation_failed')
                server.event('point_arrived', data)
        print(f'{lap + 1}바퀴 끝')
    go_home('completed')


def recover():   # run_patrol이 에러로 끝났을 때: 점으로 가던 중이면 집으로 가 보고, 안 되면 서버에 알리고 선다
    try:
        if patrol['state'] == 'working' and nav2_ready():
            return go_home('aborted')
    except Exception:
        traceback.print_exc()
    halt('device_failure', 'Patrol failed')


def go_home(end):   # 집으로 간다 (못 가면 한 번 더). 도착하면 patrol_end, 끝내 못 가면 에러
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


def halt(code, detail=None):   # 그 자리에 선다: 서버에 error를 보내고 에러 상태로 (다시 켤 때까지 새 순찰 거절)
    detail = detail or 'No data: ' + ', '.join(broken())
    x, y, _ = sensor['pose']
    server.event('error', {'code': code, 'patrol_id': patrol['id'], 'action': 'stopped',
                           'position': {'x': x, 'y': y}, 'detail': detail})
    print('정지:', code, detail)
    reset('error')


def reset(state):   # 순찰 정보를 지운다 (지나온 경로 그림은 다음 순찰까지 남긴다)
    patrol.update(state=state, id=None, home=None, points=[], stop=False)


def nav2_running():   # 다른 데서 켠 Nav2가 있으면 True (ROS에 bt_navigator가 보이는지)
    time.sleep(3)     # 켜자마자는 다른 노드가 아직 안 보여서 잠깐 기다린다
    return 'bt_navigator' in nav.get_node_names()


def main():
    for s in (signal.SIGTERM, signal.SIGHUP):   # 창이 닫혀도 Ctrl+C처럼 정리하고 끝낸다
        signal.signal(s, signal.default_int_handler)
    nav2 = None
    if nav2_running():
        print('이미 켜진 Nav2를 씀')
    else:
        print('Nav2 켜는 중... (출력:', NAV2_LOG + ')')
        # 새 세션으로 켠다: Ctrl+C가 Nav2에 바로 가지 않게 (로봇을 먼저 세우고 끈다)
        nav2 = subprocess.Popen(NAV2, stdout=open(NAV2_LOG, 'w'), stderr=subprocess.STDOUT, start_new_session=True)
    try:
        nav.waitUntilNav2Active()
        subprocess.run(['ros2', 'param', 'set', '/velocity_smoother', 'max_velocity', f'[{SPEED}, 0.0, {TURN_SPEED}]'])
        while status() is None:   # 서버에 보낼 위치와 배터리 값이 생길 때까지
            rclpy.spin_once(nav, timeout_sec=0.5)
        sensor['pose'] = pose()
        server.start(status)
        print('준비 끝. 서버 명령 기다리는 중')
        while True:
            poll()
            if patrol['state'] == 'working':
                try:
                    run_patrol()
                except Exception:   # 코드 에러가 나도 프로그램은 안 끈다
                    traceback.print_exc()
                    recover()
    except KeyboardInterrupt:
        print('중단')
    finally:
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)   # 정리하는 동안은 Ctrl+C를 또 눌러도 안 끊긴다
        server.status = lambda: None           # 끄는 중에는 서버에 상태를 안 보낸다
        try:
            if not nav.isTaskComplete():
                stop_task()                    # 로봇을 세우고 멈춘 걸 확인한다
        except Exception as e:
            print('멈췄는지 확인 못 함. 로봇이 섰는지 직접 확인!', repr(e))
        nav.destroy_node()
        if nav2:
            nav2.send_signal(signal.SIGINT)   # 이 코드가 켠 Nav2만 끈다
            nav2.wait()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
