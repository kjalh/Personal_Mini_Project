# [이동 · Nav2] Nav2 실행·속도·종료, 복도 찾기, 회전·직선 주행
# 이동 방식: 서버 점 사이를 ①복도 코너 계산 → ②60도 초과 시 제자리 회전 + 1.5m 직선 → ③Nav2+금지구역으로 장애물 회피

import asyncio
import math
import os
import signal
import subprocess
import time

import cv2
import numpy as np
import yaml
from action_msgs.msg import GoalStatus
from nav2_msgs.action import NavigateThroughPoses, Spin
from rclpy.action import ActionClient

# ===== 설정 =====
MAP = '/home/ubuntu/jubjub-maps/room_04/map.yaml'   # 교실 지도 경로
NAV2_LOG = '/home/ubuntu/nav2.log'                  # Nav2 출력 로그 파일
# 금지구역 띠 (x0, x1, y0, y1) m. ±99 = 벽 끝까지. 가운데 통로는 x 2.81~3.36
# 지도 옆 keepout.yaml이 없을 때만 이걸로 만든다 → 띠를 고치면 keepout.yaml을 지우고 다시 켜기
BANDS = [(-99, 2.81, 0.75, 2.06), (-99, 2.81, 2.36, 3.26), (-99, 2.81, 3.91, 4.86), (-99, 2.81, 5.31, 5.86),
         (3.36, 99, 0.21, 1.76), (3.36, 99, 2.16, 3.66), (3.36, 99, 4.11, 4.81), (3.36, 99, 5.36, 6.41)]
SPEED = 0.2         # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0    # 최대 회전 속도 (rad/s)
GOAL_XY = 0.15      # 도착 인정 거리 (m, 기본 0.08 → 넓혀서 미세 조정 줄임)
GOAL_YAW = 3.15     # 도착 인정 각도 (rad, 3.15 = 방향 안 따짐 / 기본 0.15)
TURN_ANGLE = 1.2    # 주행 중 제자리 회전 시작 각도 (rad, 약 69도 / 기본 0.8)
LOOKAHEAD = 0.5     # 주행 중 회전 판단 시 앞을 보는 거리 (m / 기본 0.3)
STEP = 1.5          # 직선 위 중간 점 간격 (m, 3m 미만 직선은 끝점만 보냄)
TURN_FIRST = 60     # 60도 넘게 틀어져 있으면 제자리 회전 먼저
WALL = 0.5          # 복도 찾기: 벽에서 안쪽으로 뺄 여유 (m)
NOISE = 1           # 복도 찾기: 한 줄에 검은 점 1개 이하면 빈 줄 취급
MIN_GAP = 0.25      # 복도 찾기: 최소 복도 폭 (m)
SPACE = 0.6         # 복도 찾기: 복도 간 최소 간격 (m)
THICK = 2           # 복도 찾기: 벽을 2칸(10cm) 두껍게 칠해 틈새 차단
NEAR = 0.3          # 0.3m 이내로 너무 가까운 경유지는 생략
# ================

# os.path.join / dirname / abspath: 운영체제에 맞게 파일 경로 조립
KEEPOUT_MASK = os.path.join(os.path.dirname(MAP), 'keepout.yaml')
KEEPOUT_LAUNCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'nav2_keepout.launch.py')
NAV2_CMD = ['ros2', 'launch', '/home/ubuntu/ros2_ws/src/navigation/launch/include/bringup.launch.py',
            f'map:={MAP}', 'params_file:=/home/ubuntu/ros2_ws/src/navigation/config/nav2_params.yaml',
            'namespace:=/', 'use_namespace:=false', 'autostart:=true', 'use_teb:=true', 'use_sim_time:=false']


# ===== 1. 금지구역 지도 · Nav2 실행 · 속도 · 종료 =====
def make_keepout():   # 지도 옆에 keepout.pgm / keepout.yaml 생성 (BANDS 칸만 검정 = 금지, 원래 지도는 그대로)
    folder = os.path.dirname(MAP)
    with open(MAP) as f:
        m = yaml.safe_load(f)        # yaml.safe_load: 지도 설정(YAML) 읽기
    # cv2.imread(..., IMREAD_GRAYSCALE): 지도 그림을 흑백으로 읽어 세로(h)·가로(w) 크기 확인
    h, w = cv2.imread(os.path.join(folder, m['image']), cv2.IMREAD_GRAYSCALE).shape
    res, (ox, oy, _) = m['resolution'], m['origin']
    # np.meshgrid: 모든 칸 가운데의 (x, y) 실제 좌표표 (그림 맨 윗줄이 y가 가장 큼)
    X, Y = np.meshgrid(ox + (np.arange(w) + 0.5) * res, oy + (h - 1 - np.arange(h) + 0.5) * res)
    img = np.full((h, w), 255, np.uint8)   # np.full: 전부 흰색(255 = 통과) 그림
    for x0, x1, y0, y1 in BANDS:
        img[(X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1)] = 0   # 띠 안쪽 칸만 검정(0 = 금지)
    cv2.imwrite(os.path.join(folder, 'keepout.pgm'), img)
    with open(KEEPOUT_MASK, 'w') as f:   # 해상도·원점은 원래 지도와 같게
        yaml.safe_dump({'image': 'keepout.pgm', 'mode': 'scale', 'resolution': res, 'origin': m['origin'],
                        'negate': 0, 'occupied_thresh': 0.65, 'free_thresh': 0.25}, f)
    print('금지구역 지도 만듦:', KEEPOUT_MASK, '/ 금지 칸', int((img == 0).sum()))


def start_nav2(node):   # Nav2가 없으면 금지구역을 넣어 자동 실행 (keepout.yaml 없으면 먼저 만듦)
    time.sleep(3)   # 다른 ROS 노드가 목록에 뜰 때까지 3초 대기
    if 'bt_navigator' in node.get_node_names():   # get_node_names: 현재 실행 중인 ROS 노드 이름 목록
        print('이미 켜진 Nav2를 씀 (그 Nav2에 금지구역이 있는지는 모름)')
        return None
    try:
        if not os.path.exists(KEEPOUT_LAUNCH):   # os.path.exists: 파일 존재 확인
            raise FileNotFoundError(KEEPOUT_LAUNCH)
        if not os.path.exists(KEEPOUT_MASK):
            make_keepout()
        cmd = ['ros2', 'launch', KEEPOUT_LAUNCH, f'map:={MAP}', f'mask:={KEEPOUT_MASK}']
        print('Nav2(금지구역) 켜는 중... (출력:', NAV2_LOG + ')')
    except Exception as e:
        cmd = NAV2_CMD
        print('금지구역 지도를 못 만듦 → 금지구역 없이 Nav2 켬:', repr(e))
    with open(NAV2_LOG, 'w') as log:
        # subprocess.Popen: 별도 프로그램을 백그라운드로 실행 (start_new_session: Ctrl+C 분리)
        return subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


async def set_speed():   # Nav2 최대 직진·회전 속도 및 자세 조정 기준 설정
    params = [
        ('/velocity_smoother', 'max_velocity', f'[{float(SPEED)}, 0.0, {float(TURN_SPEED)}]'),
        ('/controller_server', 'goal_checker.xy_goal_tolerance', str(float(GOAL_XY))),
        ('/controller_server', 'goal_checker.yaw_goal_tolerance', str(float(GOAL_YAW))),
        ('/controller_server', 'FollowPath.angular_dist_threshold', str(float(TURN_ANGLE))),
        ('/controller_server', 'FollowPath.forward_sampling_distance', str(float(LOOKAHEAD))),
    ]
    for node_name, name, val in params:
        # create_subprocess_exec: 터미널 명령을 비동기로 실행
        p = await asyncio.create_subprocess_exec('ros2', 'param', 'set', node_name, name, val)
        if await p.wait() != 0:   # wait(): 명령이 끝날 때까지 기다리고 성공(0) 여부 반환
            print(f'Nav2 설정 못 바꿈({name}) → 기본값 유지')


def stop_nav2(nav2):   # 직접 켠 Nav2만 정상 종료
    if nav2:
        print('Nav2 끄는 중...')
        nav2.send_signal(signal.SIGINT)   # send_signal(SIGINT): Ctrl+C와 같은 정상 종료 신호 전송
        nav2.wait()                       # 완전히 꺼질 때까지 대기


# ===== 2. 복도 경로 계산 =====
def _runs(empty, lo, res):   # 빈 칸(True)이 이어지는 구간들 → [(시작 m, 끝 m), ...]
    # np.r_: 양 끝에 0을 이어 붙임 / np.diff: 앞뒤 값 차이 계산 (0→1 시작, 1→0 끝)
    d = np.diff(np.r_[0, np.asarray(empty, int), 0])
    # np.where: 조건에 맞는 칸 번호 찾기 / tolist(): NumPy 배열을 파이썬 리스트로 변환
    starts, ends = np.where(d == 1)[0].tolist(), np.where(d == -1)[0].tolist()
    return [(lo + s * res, lo + (e - 1) * res) for s, e in zip(starts, ends)]


def find_corridor(msg, sx, sy):   # 지도에서 가운데 통로와 양쪽 책상 사이 복도 찾기. 실패 시 None
    if msg is None:
        return None
    try:
        res = msg.info.resolution
        ox, oy = msg.info.origin.position.x, msg.info.origin.position.y
        # np.array(...).reshape(세로, 가로): 1줄짜리 지도 데이터를 2차원 격자 표로 변환
        occ = np.array(msg.data).reshape(msg.info.height, msg.info.width) > 50

        wall = occ.copy()
        for _ in range(THICK):
            wall[1:] |= wall[:-1].copy(); wall[:-1] |= wall[1:].copy()
            wall[:, 1:] |= wall[:, :-1].copy(); wall[:, :-1] |= wall[:, 1:].copy()
        free = ~wall   # ~: True/False 뒤집기 (벽이 아닌 빈 칸)

        room = np.zeros_like(free)   # np.zeros_like: free와 같은 크기의 빈(False) 표 생성
        room[int((sy - oy) / res), int((sx - ox) / res)] = True
        while True:
            grow = room.copy()
            grow[1:] |= room[:-1]; grow[:-1] |= room[1:]
            grow[:, 1:] |= room[:, :-1]; grow[:, :-1] |= room[:, 1:]
            grow &= free
            if (grow == room).all():   # .all(): 모든 칸이 같아지면(더 안 번지면) 종료
                break
            room = grow

        rs, cs = room.sum(axis=1), room.sum(axis=0)   # .sum(axis=1/0): 가로줄/세로줄마다 빈 칸 개수 합산
        rows, cols = np.where(rs > rs.max() / 2)[0], np.where(cs > cs.max() / 2)[0]
        m = int(WALL / res)
        r0, r1, c0, c1 = rows.min() + m, rows.max() - m, cols.min() + m, cols.max() - m
        x0, y0 = ox + c0 * res, oy + r0 * res
        box = occ[r0:r1 + 1, c0:c1 + 1]

        a, b = max(_runs(box.sum(axis=0) <= NOISE, x0, res), key=lambda g: g[1] - g[0])
        mid, cm = (a + b) / 2, int(((a + b) / 2 - x0) / res)
        left, right = [], []
        for part, lanes in ((box[:, :cm], left), (box[:, cm:], right)):
            for lo, hi in _runs(part.sum(axis=1) <= NOISE, y0, res):
                y = (lo + hi) / 2
                if hi - lo >= MIN_GAP and (not lanes or y - lanes[-1] >= SPACE):
                    lanes.append(y)
        return mid, (b - a) / 2, left, right
    except (ValueError, IndexError):
        return None


def corridor_route(found, a, b):   # a → b 복도 경유지 목록 [..., b] (복도 없으면 직선)
    if found is None:
        return [b]
    mid, half, left, right = found

    def lane(p):   # 점 p가 속한 가장 가까운 가로 복도의 y 좌표
        if abs(p[0] - mid) <= half:
            return p[1]
        side = left if p[0] < mid else right
        return min(side, key=lambda y: abs(y - p[1]), default=p[1])

    ya, yb = lane(a), lane(b)
    way = [(a[0], ya), (b[0], yb)] if abs(ya - yb) < SPACE / 2 else [(a[0], ya), (mid, ya), (mid, yb), (b[0], yb)]
    out = []
    for p in way:
        if math.dist(p, out[-1] if out else a) > NEAR and math.dist(p, b) > NEAR:   # math.dist: 두 점 직선 거리(m)
            out.append(p)
    return out + [b]


# ===== 3. 주행 제어 (회전 · 직진 · 취소) =====
async def wait_ros(ros_future):   # ROS 비동기 결과를 await로 기다리게 연결
    # create_future: 나중에 결과가 채워질 빈 약속 상자 생성
    future = asyncio.get_running_loop().create_future()

    def done(f):
        if not future.done():
            try:
                future.set_result(f.result())
            except Exception as e:
                future.set_exception(e)

    # add_done_callback + call_soon_threadsafe: ROS가 끝나면 안전하게 asyncio 쪽에 결과 전달
    ros_future.add_done_callback(lambda f: future.get_loop().call_soon_threadsafe(done, f))
    return await future


class Navigator:

    def __init__(self, node):
        self.node = node
        # ActionClient: Nav2에 주행·회전 같은 장기 작업을 시키고 취소하는 창구
        self.line_client = ActionClient(node, NavigateThroughPoses, 'navigate_through_poses')
        self.spin_client = ActionClient(node, Spin, 'spin')
        self.goal = self.found = None
        self.idle = asyncio.Event()       # 주행 중이 아닐 때 켜짐
        self.idle.set()
        self.cancel_requested = self.cancel_sent = False
        self.faulted = False              # 원인 불명 에러 시 True → 재시작 전까지 이동 금지
        self.cancel_lock = asyncio.Lock() # asyncio.Lock: 여러 곳에서 동시에 취소해도 한 번씩만 진입

    def ready(self):   # Nav2가 주행 명령을 받을 수 있는지
        return not self.faulted and self.line_client.server_is_ready()   # server_is_ready: 액션 서버 준비 확인

    def plan(self, points):   # 순찰 시작 시 1회: 서버 점들 사이에 복도 코너를 끼워 전체 예정 경로(빨간선) 계산
        p = self.node.last_position
        self.found = find_corridor(self.node.map, p['x'], p['y'])
        print('복도를 못 찾음 → 곧게 감' if self.found is None else f'가운데 통로 x = {self.found[0]:.2f}')
        out = [(p['x'], p['y'])]
        for b in points:
            out += corridor_route(self.found, out[-1], b)
        return out

    async def go_to(self, x, y):   # 복도 경유지를 따라 (x, y)까지 이동. 도착하면 True
        p = self.node.pose()
        if not self.idle.is_set() or not self.ready() or p is None or self.node.broken():
            return False
        self.idle.clear()
        self.cancel_requested = self.cancel_sent = False
        try:
            for wx, wy in corridor_route(self.found, (p['x'], p['y']), (x, y)):
                if not await self.line(wx, wy):
                    return False
            return True
        except BaseException:
            self.faulted = True
            print('Nav2 목표가 어떻게 됐는지 모름. 로봇이 섰는지 직접 확인!')
            raise
        finally:
            self.goal = None
            self.idle.set()

    async def line(self, x, y):   # 60도 넘게 틀어져 있으면 제자리 회전 후 직진
        p = self.node.pose()
        if p is None or self.cancel_requested:
            return False
        x0, y0 = p['x'], p['y']
        yaw = math.atan2(y - y0, x - x0)   # math.atan2: 목적지 방향 각도(라디안) 계산
        turn = (yaw - p['yaw'] + math.pi) % (2 * math.pi) - math.pi
        # math.degrees: 라디안 각도를 도(°) 단위로 변환
        if abs(math.degrees(turn)) > TURN_FIRST and self.spin_client.server_is_ready():
            spin = Spin.Goal(target_yaw=float(turn))
            spin.time_allowance.sec = 10
            await self.send(self.spin_client, spin)
        if self.cancel_requested:
            return False
        n = max(1, int(math.dist((x0, y0), (x, y)) / STEP))
        poses = [self.node.to_pose(x0 + (x - x0) * k / n, y0 + (y - y0) * k / n, yaw) for k in range(1, n + 1)]
        return await self.send(self.line_client, NavigateThroughPoses.Goal(poses=poses))

    async def send(self, client, goal):   # Nav2에 목표 1개 전송 후 결과 대기
        handle = await wait_ros(client.send_goal_async(goal))   # send_goal_async: 목표 전송 (수락 여부 응답)
        if not handle.accepted:
            print('Nav2가 목표를 거절함')
            return False
        self.goal = handle
        try:
            if self.cancel_requested:
                await self.cancel()
            result = await wait_ros(handle.get_result_async())  # get_result_async: 도착/실패 결과 대기
        finally:
            self.goal = None
        return result.status == GoalStatus.STATUS_SUCCEEDED

    async def cancel(self):   # 현재 주행 목표 취소
        if self.idle.is_set():
            return
        self.cancel_requested = True
        async with self.cancel_lock:
            if self.goal is not None and not self.cancel_sent:
                # cancel_goal_async: 진행 중인 Nav2 주행 취소 요청
                answer = await asyncio.wait_for(wait_ros(self.goal.cancel_goal_async()), 5.0)
                self.cancel_sent = True
                if not answer.goals_canceling:
                    print('Nav2가 취소를 안 받음. 끝날 때까지 기다린다')
