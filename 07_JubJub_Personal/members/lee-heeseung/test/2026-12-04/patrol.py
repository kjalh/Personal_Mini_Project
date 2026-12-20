# 서버 순찰 주행: 서버가 준 점을 seq 순서대로 선을 따라 돌고(12-03 patrol.py의 face/line 방식) 집(home)으로 온다.
# 실행 (로봇): export ROBOT_SERVER_URL=... ROBOT_ID=... ROBOT_TOKEN=...   그다음  python3 patrol.py
# START_NAV2 = True면 Nav2도 이 코드가 켜고 끈다. 앱 자동 실행은 켜 둔 채로 한다.
# 로봇은 원점 테이프 자리에 같은 방향으로 두고 켠다 (Nav2가 처음 위치를 지도 원점으로 잡음).

import math
import os
import signal
import subprocess
import time

import rclpy
from rclpy.signals import SignalHandlerOptions
from rclpy.qos import QoSProfile, DurabilityPolicy, qos_profile_sensor_data
from rclpy.time import Time
from geometry_msgs.msg import PoseStamped
from nav_msgs.msg import Path
from sensor_msgs.msg import CompressedImage, LaserScan
from std_msgs.msg import UInt16
from tf2_ros import Buffer, TransformListener, TransformException
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult

from server import Server

# ===== 설정 =====
START_NAV2 = True     # True: 이 코드가 Nav2를 켜고 끈다 / False: 다른 창에서 켜 둔 Nav2를 쓴다
MAP = '/home/ubuntu/jubjub-maps/room_04/map.yaml'
NAV2_LOG = '/home/ubuntu/nav2.log'   # Nav2 출력은 화면 대신 여기에 쌓인다
STEP = 0.5            # 선 위에 이 간격(m)마다 지나갈 점을 찍는다
TURN_FIRST = 60       # 다음 선이 이 각도(도)보다 옆·뒤면 제자리에서 먼저 돈다
LAPS = 1              # 서버 점들을 몇 바퀴 돌지 (point_arrived는 첫 바퀴만 보냄)
SPEED = 0.2           # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0      # 최대 회전 속도 (rad/s)
MIN_VOLT = 10.0       # 배터리가 이 전압(V)보다 낮으면 출발 안 함, 순찰 중이면 집으로
LIDAR_TIMEOUT = 2.0   # /scan_raw, /scan이 이 시간(초) 안 오면 라이다 고장 (jubjub lidar_watchdog과 같음)
CAMERA_TIMEOUT = 5.0  # 카메라 JPEG가 이 시간(초) 안 오면 카메라 고장 (jubjub와 같음)
TRAIL_STEP = 0.2      # 이만큼(m) 움직일 때마다 지나온 경로에 점을 찍는다
# ================

# 실행방법.md 창 2의 Nav2 켜기 명령과 같다
NAV2 = ['ros2', 'launch', '/home/ubuntu/ros2_ws/src/navigation/launch/include/bringup.launch.py',
        f'map:={MAP}', 'params_file:=/home/ubuntu/ros2_ws/src/navigation/config/nav2_params.yaml',
        'namespace:=/', 'use_namespace:=false', 'autostart:=true', 'use_teb:=true', 'use_sim_time:=false']

sensor = {'volt': 0.0, 'scan_raw': 0.0, 'scan': 0.0, 'camera': 0.0, 'pose': None}  # 전압, 마지막으로 받은 시각, 마지막 위치
patrol = {'state': 'idle', 'id': None, 'home': None, 'points': [], 'stop': False}  # 지금 순찰 (state는 서버에 보내는 값)
trail = []                                                                          # 지나온 경로 [(x, y), ...]


def on_camera(msg):   # JPEG 영상이 오면 카메라 정상 (jubjub robot_inputs와 같은 확인)
    fmt = msg.format.lower()
    if msg.data and ('jpeg' in fmt or 'jpg' in fmt):
        sensor['camera'] = time.monotonic()


rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
nav = BasicNavigator()                 # Nav2 조종, 토픽 받기, 경로 보내기를 이 노드 하나로 한다
tf = Buffer()
tf_listener = TransformListener(tf, nav)
latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)   # viewer를 나중에 켜도 받게
route_pub = nav.create_publisher(Path, '/patrol_route', latched)   # 갈 경로
trail_pub = nav.create_publisher(Path, '/patrol_trail', latched)   # 지나온 경로
nav.create_subscription(UInt16, '/ros_robot_controller/battery', lambda m: sensor.update(volt=m.data / 1000), 10)  # mV → V
nav.create_subscription(LaserScan, '/scan_raw', lambda m: sensor.update(scan_raw=time.monotonic()), qos_profile_sensor_data)
nav.create_subscription(LaserScan, '/scan', lambda m: sensor.update(scan=time.monotonic()), qos_profile_sensor_data)
nav.create_subscription(CompressedImage, '/depth_cam/rgb/image_raw/compressed', on_camera, qos_profile_sensor_data)
server = Server(os.environ['ROBOT_SERVER_URL'], int(os.environ['ROBOT_ID']), os.environ['ROBOT_TOKEN'])


def pose():   # 내 위치 (x, y, yaw): TF map→base_footprint. 못 읽으면 None (잘 안 되면 /amcl_pose로 바꾸기)
    try:
        t = tf.lookup_transform('map', 'base_footprint', Time())
    except TransformException:
        return None
    p, q = t.transform.translation, t.transform.rotation
    return p.x, p.y, math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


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


def status():   # 서버에 보낼 내 상태 (jubjub와 같은 모양). 위치를 모르면 None
    p = pose()
    if p is None:
        return None
    return {'state': patrol['state'], 'patrol_id': patrol['id'],
            'position': {'x': p[0], 'y': p[1], 'yaw': p[2]}, 'battery_voltage': sensor['volt']}


def broken():   # 고장 난 것 목록: 위치, 라이다(/scan_raw·/scan 둘 다), 카메라
    now = time.monotonic()
    checks = {'pose': pose() is None,
              'lidar': now - min(sensor['scan_raw'], sensor['scan']) > LIDAR_TIMEOUT,
              'camera': now - sensor['camera'] > CAMERA_TIMEOUT}
    return [name for name, bad in checks.items() if bad]


def problem(home=False):   # 멈춰야 하는 이유. 없으면 None
    if broken():
        return 'sensor'        # 위치·라이다·카메라 고장 → 그 자리에서 정지
    if home:
        return None            # 집에 가는 중에는 서버 정지·배터리는 안 본다
    if patrol['stop']:
        return 'stop'          # 서버가 멈추라고 함 → 집으로
    if sensor['volt'] < MIN_VOLT:
        return 'battery'       # 배터리 부족 → 집으로
    return None


def poll():   # 자주 부른다: ROS 값 받기, 지나온 경로 기록, 서버 명령 처리
    rclpy.spin_once(nav, timeout_sec=0.1)
    p = pose()
    if p:
        sensor['pose'] = p     # 마지막으로 안 위치 (에러 보낼 때 씀)
        moving = patrol['state'] in ('working', 'returning')
        if moving and (not trail or math.dist(trail[-1], p[:2]) >= TRAIL_STEP):
            trail.append(p[:2])
            trail_pub.publish(path(trail))
    while not server.commands.empty():
        handle(server.commands.get())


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
    if problem():
        return server.ack(c, False, 'map_pose_lidar_or_battery_not_ready')
    try:
        home, points = read_route(d)
    except (KeyError, TypeError, ValueError):
        return server.ack(c, False, 'invalid_patrol_route')
    if server.ack(c, True):               # ACK를 보낸 뒤에만 출발한다
        begin(d['patrol_id'], home, points)


def begin(pid, home, points):   # 순찰 시작: 갈 경로(/patrol_route)를 그리고 지나온 경로는 지운다
    patrol.update(state='working', id=pid, home=home, points=points, stop=False)
    route_pub.publish(path([pose()[:2]] + [(x, y) for _, x, y in points] + [home]))
    trail.clear()
    trail_pub.publish(path(trail))
    print(f'순찰 {pid} 시작: 점 {len(points)}개, {LAPS}바퀴')


def wait_task(home):   # Nav2 일이 끝날 때까지 기다린다. 멈춰야 하면 취소하고 그 이유를 돌려준다
    while not nav.isTaskComplete():
        poll()
        why = problem(home)
        if why:
            nav.cancelTask()
            return why
    return 'arrived' if nav.getResult() == TaskResult.SUCCEEDED else 'failed'


def line(b, home=False):   # 지금 자리에서 b까지 선을 따라 간다 → 'arrived' / 'failed' / 멈춘 이유
    why = problem(home)
    if why:
        return why
    x, y, yaw = pose()
    heading = math.atan2(b[1] - y, b[0] - x)                     # 선 방향
    turn = (heading - yaw + math.pi) % (2 * math.pi) - math.pi
    if abs(math.degrees(turn)) > TURN_FIRST and nav.spin(spin_dist=turn):   # 옆·뒤면 제자리에서 먼저 돈다
        why = wait_task(home)
        if why not in ('arrived', 'failed'):                     # 도는 게 실패해도 그냥 간다
            return why
    n = max(1, int(math.dist((x, y), b) / STEP))
    poses = [to_pose(x + (b[0] - x) * k / n, y + (b[1] - y) * k / n, heading) for k in range(1, n + 1)]
    if not nav.goThroughPoses(poses):
        return 'failed'
    return wait_task(home)


def run_patrol():   # 서버 점들을 LAPS바퀴 돌고 집으로
    for lap in range(LAPS):
        for seq, x, y in patrol['points']:
            result = line((x, y))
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


def go_home(end):   # 집으로 간다 (못 가면 한 번 더). 도착하면 patrol_end, 끝내 못 가면 에러
    patrol['state'] = 'returning'
    print('집으로 감:', end)
    for _ in range(2):
        result = line(patrol['home'], home=True)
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


def main():
    for s in (signal.SIGTERM, signal.SIGHUP):   # 창이 닫혀도 Ctrl+C처럼 정리하고 끝낸다
        signal.signal(s, signal.default_int_handler)
    nav2 = None
    if START_NAV2:
        print('Nav2 켜는 중... (출력:', NAV2_LOG + ')')
        # 새 세션으로 켠다: Ctrl+C가 Nav2에 바로 가지 않게 (로봇을 먼저 세우고 끈다)
        nav2 = subprocess.Popen(NAV2, stdout=open(NAV2_LOG, 'w'), stderr=subprocess.STDOUT, start_new_session=True)
    try:
        nav.waitUntilNav2Active()
        subprocess.run(['ros2', 'param', 'set', '/velocity_smoother', 'max_velocity', f'[{SPEED}, 0.0, {TURN_SPEED}]'])
        while pose() is None or not sensor['volt']:   # 서버에 보낼 위치와 배터리 값이 생길 때까지
            rclpy.spin_once(nav, timeout_sec=0.5)
        sensor['pose'] = pose()
        server.start(status)
        print('준비 끝. 서버 명령 기다리는 중')
        while True:
            poll()
            if patrol['state'] == 'working':
                run_patrol()
    except KeyboardInterrupt:
        print('중단')
    finally:
        if not nav.isTaskComplete():
            nav.cancelTask()
        nav.destroy_node()
        if nav2:
            nav2.send_signal(signal.SIGINT)   # Nav2도 끈다
            nav2.wait()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
