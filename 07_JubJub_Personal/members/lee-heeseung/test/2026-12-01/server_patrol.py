# 서버 연결 순회: 서버가 보낸 지점(points)을 순서대로 돌고 분리수거장(home)으로 돌아온다.
# 통신 규칙: Confluence '로봇 - 서버' 문서 (WebSocket)
# 먼저 Nav2(지도+위치)를 켜 두고 실행: python3 server_patrol.py

import json
import math
import os
import signal
import time
import uuid
from datetime import datetime, timedelta, timezone

import rclpy
from rclpy.signals import SignalHandlerOptions
from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from std_msgs.msg import UInt16
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult
from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

# ===== 설정 =====
SERVER = 'ws://<서버주소>:<포트>/ws/robots'    # 서버 주소 (팀원에게 받기)
ROBOT_ID = '1'                                  # 로봇 id (웹에서 로봇 등록할 때 정해짐)
TOKEN = '<로봇 토큰>'                            # 웹에서 한 번만 보여주는 토큰
STEP = 0.5          # 선 위에 이 간격(m)마다 지나갈 점을 찍는다
TURN_FIRST = 60     # 다음 지점이 이 각도(도)보다 옆·뒤면 제자리에서 먼저 돈다
SPEED = 0.2         # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0    # 최대 회전 속도 (rad/s)
STATUS_EVERY = 3    # 상태 보고 간격 (초)
RETRY_WAIT = 3      # 지점을 못 가면 이만큼 기다렸다 한 번 더 (초)
MAX_SKIP = 2        # 연속으로 이만큼 건너뛰면 복귀
# ================

KST = timezone(timedelta(hours=9))     # 한국 시간

robot = {'x': None, 'y': None, 'yaw': 0.0, 'volt': 0.0}                    # 내 위치·배터리 (토픽이 알려줌)
job = {'state': 'idle', 'patrol_id': None, 'start': None, 'stop': False}   # 내 상태, 받은 명령
link = {'ws': None, 'ready': False, 'hello': None, 'retry_at': 0, 'wait': 1, 'status_at': 0}   # 서버 연결
outbox = {}                                                                # 서버 답(ack)을 아직 못 받은 결과


# amcl이 위치를 보낼 때마다 불려서 robot에 적는다
def on_pose(msg):
    p = msg.pose.pose
    robot['x'], robot['y'] = p.position.x, p.position.y
    robot['yaw'] = 2 * math.atan2(p.orientation.z, p.orientation.w)   # 방향 (라디안)


# 배터리 전압이 올 때마다 불린다
def on_battery(msg):
    robot['volt'] = msg.data / 1000                                   # mV → V


# 지금 위치 (오류·탐지 보고에 넣음)
def here():
    return {'x': robot['x'], 'y': robot['y']}


# (x, y, 도) → Nav2 목적지
def make_goal(nav, x, y, degrees):
    goal = PoseStamped()
    goal.header.frame_id = 'map'
    goal.header.stamp = nav.get_clock().now().to_msg()
    goal.pose.position.x = float(x)
    goal.pose.position.y = float(y)
    half = math.radians(degrees) / 2
    goal.pose.orientation.z = math.sin(half)
    goal.pose.orientation.w = math.cos(half)
    return goal


# ---------- 서버 통신 ----------
# 모든 메시지의 공통 형식 (문서 3번)
def make_msg(kind, data, request_id=None):
    msg = {'type': kind, 'message_id': str(uuid.uuid4()),
           'occurred_at': datetime.now(KST).isoformat(), 'data': data}
    if request_id:                                      # ack일 때만: 어떤 메시지에 답하는지
        msg['request_id'] = request_id
    return msg


def send(msg):
    try:
        link['ws'].send(json.dumps(msg))
    except ConnectionClosed:                            # 끊긴 건 poll()이 알아채고 다시 접속
        pass


# 결과 보내기 (도착·종료·오류). 지금 순찰 번호를 붙이고, 서버 ack를 받을 때까지 outbox에 보관
def report(kind, **data):
    msg = make_msg(kind, {'patrol_id': job['patrol_id'], **data})
    outbox[msg['message_id']] = msg
    if link['ready']:
        send(msg)


# 서버 명령에 답하기: 수락 / 거절(사유)
def reply(cmd, ok, reason):
    data = {'result': 'accepted'} if ok else {'result': 'rejected', 'reason': reason}
    send(make_msg('ack', data, cmd['message_id']))


# hello·status에 넣는 내 상태
def my_state():
    return {'state': job['state'], 'patrol_id': job['patrol_id'], 'battery_voltage': robot['volt'],
            'position': {'x': robot['x'], 'y': robot['y'], 'yaw': robot['yaw']}}


# 서버 접속 → hello. 실패하면 1, 2, 4 … 30초 뒤 다시
def connect_server():
    if time.time() < link['retry_at']:
        return
    try:
        link['ws'] = connect(SERVER, open_timeout=3,
                             additional_headers={'X-Robot-Id': ROBOT_ID, 'Authorization': f'Bearer {TOKEN}'})
    except InvalidStatus as e:                          # 서버가 거절 (id·토큰·주소 틀림) → 다시 안 함
        print('서버가 접속을 거절함. id·토큰·주소 확인:', e)
        link['retry_at'] = math.inf
        return
    except (OSError, InvalidHandshake) as e:            # 서버 꺼짐, 와이파이 끊김
        print(f'서버 접속 실패, {link["wait"]}초 뒤 다시:', e)
        link['retry_at'] = time.time() + link['wait']
        link['wait'] = min(link['wait'] * 2, 30)
        return
    print('서버 접속')
    link['wait'] = 1
    hello = make_msg('hello', {**my_state(), 'pending_count': len(outbox)})
    link['hello'] = hello['message_id']
    send(hello)


# 서버에서 온 메시지 처리
def handle(msg):
    kind, data = msg.get('type'), msg.get('data', {})
    if kind == 'ack':                                   # 내가 보낸 결과를 서버가 받음
        outbox.pop(msg['request_id'], None)
        if msg['request_id'] == link['hello']:          # hello 답 → 그동안 못 보낸 결과를 순서대로
            link['ready'] = True
            for m in outbox.values():
                send(m)
    elif kind == 'patrol_start':                        # 순찰 시작 명령
        ok = job['state'] == 'idle'
        reply(msg, ok, 'error_state' if job['state'] == 'error' else 'already_working')
        if ok:
            job.update(state='working', patrol_id=data['patrol_id'], start=data)
    elif kind == 'patrol_stop':                         # 순찰 중지 명령
        ok = job['state'] == 'working'
        reply(msg, ok, 'not_working')
        if ok:
            job['stop'] = True
    else:
        print('서버:', msg)                             # 오류 응답 등


# 자주 불러서 서버와 주고받기: 접속, 3초마다 상태 보고, 온 메시지 처리
def poll():
    if link['ws'] is None:
        connect_server()
        return
    if link['ready'] and time.time() - link['status_at'] >= STATUS_EVERY:
        link['status_at'] = time.time()
        send(make_msg('status', my_state()))
    try:
        while True:                                     # 와 있는 메시지 모두 처리
            handle(json.loads(link['ws'].recv(timeout=0)))
    except TimeoutError:                                # 더 온 게 없음
        pass
    except ConnectionClosed as e:
        code = e.rcvd.code if e.rcvd else None
        print('서버 연결 끊김, 종료 코드:', code)
        link.update(ws=None, ready=False)
        if code in (4001, 4401):                        # 다른 프로그램이 같은 로봇으로 접속 / 인증 실패 → 다시 안 함
            link['retry_at'] = math.inf


# ---------- 순회 ----------
# Nav2 이동이 끝날 때까지 서버와 주고받으며 기다림. 도착하면 True
def wait(nav):
    while not nav.isTaskComplete():                     # 0.1초씩 기다리며 확인
        poll()
        if job['stop']:                                 # 순찰 중지 명령 → 이동 취소
            nav.cancelTask()
            return False
    return nav.getResult() == TaskResult.SUCCEEDED


# sec초 동안 서버와 주고받으며 기다림
def pause(nav, sec):
    end = time.time() + sec
    while time.time() < end and not job['stop']:
        rclpy.spin_once(nav, timeout_sec=0.1)
        poll()


# 목표가 옆·뒤에 있으면 제자리에서 돌아 앞을 보게 한다
def face(nav, x, y):
    want = math.atan2(y - robot['y'], x - robot['x'])
    turn = (want - robot['yaw'] + math.pi) % (2 * math.pi) - math.pi
    if abs(math.degrees(turn)) > TURN_FIRST:
        nav.spin(spin_dist=turn)
        wait(nav)


# 지금 위치 → b 직선을 STEP 간격 점들로 나눠 지나간다. 도착하면 True
def go(nav, b):
    a = (robot['x'], robot['y'])
    face(nav, *b)
    n = max(1, int(math.dist(a, b) / STEP))
    deg = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
    poses = [make_goal(nav, a[0] + (b[0] - a[0]) * k / n,
                            a[1] + (b[1] - a[1]) * k / n, deg) for k in range(1, n + 1)]
    nav.goThroughPoses(poses)
    return wait(nav)


# 순찰 한 번: 지점들 → 분리수거장
def patrol(nav, data):
    end, skips = 'completed', 0
    for p in data['points']:                            # 서버가 seq 순서로 보내 줌
        b = (p['x'], p['y'])
        ok = go(nav, b)
        if not ok and not job['stop']:                  # 못 감 → 잠깐 기다렸다 한 번 더
            pause(nav, RETRY_WAIT)
            ok = go(nav, b)
        if job['stop']:                                 # 순찰 중지 명령 → 남은 지점 그만
            end = 'stopped'
            break
        if ok:
            skips = 0
            report('point_arrived', seq=p['seq'], result='arrived')
        else:
            skips += 1
            report('point_arrived', seq=p['seq'], result='skipped', reason='blocked')
        if skips >= MAX_SKIP:                           # 연속으로 못 감 → 길이 막힘
            end = 'aborted'
            report('error', code='path_blocked', action='returning', position=here())
            break
    job.update(state='returning', stop=False)           # 분리수거장으로 (복귀 중엔 중지 명령 거절)
    if go(nav, (data['home']['x'], data['home']['y'])):
        report('patrol_end', result=end)
        job.update(state='idle', patrol_id=None)
    else:                                               # 복귀 실패 → 그 자리에 멈춤, 사람이 조치
        report('error', code='return_failed', action='stopped', position=here())
        job.update(state='error', patrol_id=None)


def main():
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)     # Ctrl+C를 파이썬이 받게 (finally에서 정지)
    for s in (signal.SIGTERM, signal.SIGHUP):                      # kill·SSH 끊김도 Ctrl+C처럼
        signal.signal(s, signal.default_int_handler)

    nav = BasicNavigator()
    nav.create_subscription(PoseWithCovarianceStamped, '/amcl_pose', on_pose, 10)
    nav.create_subscription(UInt16, '/ros_robot_controller/battery', on_battery, 1)
    try:
        nav.waitUntilNav2Active()
        os.system(f'ros2 param set /velocity_smoother max_velocity "[{SPEED}, 0.0, {TURN_SPEED}]"')
        print('위치·배터리 기다리는 중')
        while robot['x'] is None or robot['volt'] == 0:
            rclpy.spin_once(nav, timeout_sec=0.5)

        while True:                                     # 서버 명령 기다리기 → 순찰 → 반복
            rclpy.spin_once(nav, timeout_sec=0.1)
            poll()
            if job['start']:
                patrol(nav, job['start'])
                job['start'] = None

    except KeyboardInterrupt:
        print('중단')
    finally:
        if not nav.isTaskComplete():                    # 가는 중이면 취소 → 로봇 정지
            nav.cancelTask()
        if link['ws']:                                  # 서버에 정상 종료 알림
            link['ws'].close()
        nav.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
