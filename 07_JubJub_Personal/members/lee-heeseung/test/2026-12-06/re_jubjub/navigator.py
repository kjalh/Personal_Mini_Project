# Nav2 조종: 지금 자리에서 목표까지 복도를 따라 간다 (복도는 corridor.py가 지도에서 찾는다).
# 꺾이는 곳까지는 곧은 선이다 (12-04 patrol.py의 line과 같음).
# 많이 돌아야 하면 제자리에서 먼저 돌고(Spin), 선 위에 찍은 점들을 차례로 지나간다(NavigateThroughPoses).

import asyncio
import math

from action_msgs.msg import GoalStatus
from nav2_msgs.action import NavigateThroughPoses, Spin
from rclpy.action import ActionClient

from . import corridor

# ===== 설정 =====
STEP = 0.5        # 선 위에 이 간격(m)마다 지나갈 점을 찍는다
TURN_FIRST = 60   # 이 각도(도)보다 많이 돌아야 하면 제자리에서 먼저 돈다
# ================


async def wait_ros(ros_future):   # rclpy Future를 asyncio에서 기다린다
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def settle(f):
        if not future.done():   # asyncio 쪽에서 이미 취소됐으면 늦게 온 결과는 버린다
            try:
                future.set_result(f.result())
            except Exception as e:
                future.set_exception(e)

    ros_future.add_done_callback(lambda f: loop.call_soon_threadsafe(settle, f))
    return await future


class Navigator:

    def __init__(self, node):
        self.node = node
        self.line_client = ActionClient(node, NavigateThroughPoses, 'navigate_through_poses')
        self.spin_client = ActionClient(node, Spin, 'spin')
        self.goal = None                 # Nav2가 받아서 하고 있는 목표
        self.idle = asyncio.Event()      # go_to가 안 돌고 있으면 set
        self.idle.set()
        self.cancel_requested = False
        self.cancel_sent = False
        self.cancel_lock = asyncio.Lock()
        self.faulted = False             # 목표가 어떻게 끝났는지 모르게 되면 True → 다시 켤 때까지 안 움직인다
        self.found = None                # 지도에서 찾은 가운데 통로와 복도 (plan이 찾는다). None이면 곧게 간다

    def ready(self):
        return not self.faulted and self.line_client.server_is_ready()

    def plan(self, points):   # 순찰 시작: 지도에서 복도를 찾고, 지금 자리에서 points를 차례로 갈 때 지나갈 점들을 돌려준다
        p = self.node.last_position
        self.found = corridor.find(self.node.map, p['x'], p['y'])
        print('복도를 못 찾음 → 곧게 감' if self.found is None else f'가운데 통로 x = {self.found[0]:.2f}')
        out = [(p['x'], p['y'])]
        for b in points:
            out += corridor.route(self.found, out[-1], b)
        return out

    async def go_to(self, x, y):   # 지금 자리에서 (x, y)까지 복도를 따라 간다. 도착하면 True
        if not self.idle.is_set() or not self.ready() or self.node.broken():
            return False
        pose = self.node.position   # broken()이 방금 읽은 위치 (server.py 스레드가 그새 None으로 바꿨을 수 있다)
        if pose is None:
            return False
        self.idle.clear()
        self.cancel_requested = self.cancel_sent = False
        try:
            for wx, wy in corridor.route(self.found, (pose['x'], pose['y']), (x, y)):   # 꺾이는 곳마다 곧게
                if not await self.line(wx, wy):
                    return False
            return True
        except BaseException:
            self.faulted = True   # 목표가 어떻게 됐는지 모른다 → 두 번째 목표는 보내지 않는다
            print('Nav2 목표가 어떻게 됐는지 모름. 로봇이 섰는지 직접 확인!')
            raise
        finally:
            self.goal = None
            self.idle.set()

    async def line(self, x, y):   # 지금 자리에서 (x, y)까지 곧게 간다. 도착하면 True
        self.node.refresh_pose()
        pose = self.node.position
        if pose is None or self.cancel_requested:   # 위치를 모르거나 취소가 왔으면 다음 선은 안 보낸다
            return False
        x0, y0 = pose['x'], pose['y']
        yaw = math.atan2(y - y0, x - x0)                                 # 선 방향
        turn = (yaw - pose['yaw'] + math.pi) % (2 * math.pi) - math.pi   # 지금 방향에서 돌아야 할 각도
        if abs(math.degrees(turn)) > TURN_FIRST and self.spin_client.server_is_ready():
            spin = Spin.Goal()                        # 옆·뒤면 제자리에서 먼저 돈다
            spin.target_yaw = turn
            spin.time_allowance.sec = 10
            await self.send(self.spin_client, spin)   # 도는 게 실패해도 그냥 간다
        if self.cancel_requested:                     # 도는 사이에 취소가 왔으면 선은 안 보낸다
            return False
        n = max(1, int(math.dist((x0, y0), (x, y)) / STEP))
        line = NavigateThroughPoses.Goal()            # 선 위에 STEP 간격으로 찍은 점들을 차례로 지나간다
        line.poses = [self.node.to_pose(x0 + (x - x0) * k / n, y0 + (y - y0) * k / n, yaw) for k in range(1, n + 1)]
        return await self.send(self.line_client, line)

    async def send(self, client, goal):   # 액션 목표 하나를 보내고 끝날 때까지 기다린다. 성공하면 True
        handle = await wait_ros(client.send_goal_async(goal))
        if not handle.accepted:
            print('Nav2가 목표를 거절함')
            return False
        self.goal = handle
        try:
            if self.cancel_requested:   # 목표를 보내는 사이에 취소가 왔으면 바로 취소한다
                await self.cancel()
            result = await wait_ros(handle.get_result_async())
        finally:
            self.goal = None
        return result.status == GoalStatus.STATUS_SUCCEEDED

    async def cancel(self):   # 지금 목표를 취소한다. 결과는 go_to가 받는다
        if self.idle.is_set():
            return
        self.cancel_requested = True
        async with self.cancel_lock:   # 두 곳에서 같이 불러도 취소는 한 번만 보낸다
            if self.goal is not None and not self.cancel_sent:
                answer = await asyncio.wait_for(wait_ros(self.goal.cancel_goal_async()), 5.0)
                self.cancel_sent = True
                if not answer.goals_canceling:
                    print('Nav2가 취소를 안 받음. 끝날 때까지 기다린다')
