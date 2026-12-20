# Nav2 주행·복도 경로: 지도에서 복도를 찾아 제자리 회전(Spin) + 직선 주행(NavigateThroughPoses).

import asyncio
import math

import numpy as np
from action_msgs.msg import GoalStatus
from nav2_msgs.action import NavigateThroughPoses, Spin
from rclpy.action import ActionClient

# ===== 설정 =====
STEP = 0.5        # 직선 위 경유점 간격(m)
TURN_FIRST = 60   # 이 각도(도) 초과 시 제자리 회전 먼저
WALL = 0.5        # 복도 찾기: 벽에서 안쪽으로 뺄 여유(m)
NOISE = 1         # 한 줄에 검은 점이 이 개수 이하면 빈 줄로 간주
MIN_GAP = 0.25    # 복도로 볼 최소 빈 폭(m)
SPACE = 0.6       # 복도 간 최소 간격(m)
THICK = 2         # 벽 팽창 칸 수 (벽 틈 누수 방지)
NEAR = 0.3        # 이보다 가까운 경유지는 생략(m)
# ================


def _runs(empty, lo, res):   # True 연속 구간 → [(시작 m, 끝 m), ...]
    d = np.diff(np.r_[0, np.asarray(empty, int), 0])
    starts, ends = np.where(d == 1)[0].tolist(), np.where(d == -1)[0].tolist()
    return [(lo + s * res, lo + (e - 1) * res) for s, e in zip(starts, ends)]


def find_corridor(msg, sx, sy):   # 지도 → (통로 x, 반폭, 왼쪽 복도들, 오른쪽 복도들). 실패 시 None
    if msg is None:
        return None
    try:
        res = msg.info.resolution
        ox, oy = msg.info.origin.position.x, msg.info.origin.position.y
        occ = np.array(msg.data).reshape(msg.info.height, msg.info.width) > 50

        wall = occ.copy()
        for _ in range(THICK):   # 3×3 벽 팽창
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


def corridor_route(found, a, b):   # a → b 복도 경유지 [..., b]
    if found is None:
        return [b]
    mid, half, left, right = found

    def lane(p):
        if abs(p[0] - mid) <= half:
            return p[1]
        side = left if p[0] < mid else right
        return min(side, key=lambda y: abs(y - p[1]), default=p[1])

    ya, yb = lane(a), lane(b)
    way = [(a[0], ya), (b[0], yb)] if abs(ya - yb) < SPACE / 2 else [(a[0], ya), (mid, ya), (mid, yb), (b[0], yb)]
    out = []
    for p in way:
        if math.dist(p, out[-1] if out else a) > NEAR and math.dist(p, b) > NEAR:
            out.append(p)
    return out + [b]


async def wait_ros(ros_future):   # rclpy Future를 asyncio에서 대기
    future = asyncio.get_running_loop().create_future()

    def done(f):
        if not future.done():
            try:
                future.set_result(f.result())
            except Exception as e:
                future.set_exception(e)

    ros_future.add_done_callback(lambda f: future.get_loop().call_soon_threadsafe(done, f))
    return await future


class Navigator:

    def __init__(self, node):
        self.node = node
        self.line_client = ActionClient(node, NavigateThroughPoses, 'navigate_through_poses')
        self.spin_client = ActionClient(node, Spin, 'spin')
        self.goal = self.found = None
        self.idle = asyncio.Event()
        self.idle.set()
        self.cancel_requested = self.cancel_sent = self.faulted = False
        self.cancel_lock = asyncio.Lock()

    def ready(self):
        return not self.faulted and self.line_client.server_is_ready()

    def plan(self, points):   # 복도 탐색 + 전체 예상 경로 계산
        p = self.node.last_position
        self.found = find_corridor(self.node.map, p['x'], p['y'])
        print('복도를 못 찾음 → 곧게 감' if self.found is None else f'가운데 통로 x = {self.found[0]:.2f}')
        out = [(p['x'], p['y'])]
        for b in points:
            out += corridor_route(self.found, out[-1], b)
        return out

    async def go_to(self, x, y):   # 복도를 따라 (x, y)까지 이동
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

    async def line(self, x, y):   # 직선 이동 (필요 시 제자리 회전 먼저)
        p = self.node.pose()
        if p is None or self.cancel_requested:
            return False
        x0, y0 = p['x'], p['y']
        yaw = math.atan2(y - y0, x - x0)
        turn = (yaw - p['yaw'] + math.pi) % (2 * math.pi) - math.pi
        if abs(math.degrees(turn)) > TURN_FIRST and self.spin_client.server_is_ready():
            spin = Spin.Goal(target_yaw=turn)
            spin.time_allowance.sec = 10
            await self.send(self.spin_client, spin)
        if self.cancel_requested:
            return False
        n = max(1, int(math.dist((x0, y0), (x, y)) / STEP))
        poses = [self.node.to_pose(x0 + (x - x0) * k / n, y0 + (y - y0) * k / n, yaw) for k in range(1, n + 1)]
        return await self.send(self.line_client, NavigateThroughPoses.Goal(poses=poses))

    async def send(self, client, goal):
        handle = await wait_ros(client.send_goal_async(goal))
        if not handle.accepted:
            print('Nav2가 목표를 거절함')
            return False
        self.goal = handle
        try:
            if self.cancel_requested:
                await self.cancel()
            result = await wait_ros(handle.get_result_async())
        finally:
            self.goal = None
        return result.status == GoalStatus.STATUS_SUCCEEDED

    async def cancel(self):
        if self.idle.is_set():
            return
        self.cancel_requested = True
        async with self.cancel_lock:
            if self.goal is not None and not self.cancel_sent:
                answer = await asyncio.wait_for(wait_ros(self.goal.cancel_goal_async()), 5.0)
                self.cancel_sent = True
                if not answer.goals_canceling:
                    print('Nav2가 취소를 안 받음. 끝날 때까지 기다린다')
