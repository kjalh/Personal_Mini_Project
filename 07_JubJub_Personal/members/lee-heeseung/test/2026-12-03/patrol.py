# 순회 주행 (지도 보고): SLAM 지도에서 가운데 통로와 가로 복도를 스스로 찾아 돈다.
# 좌표를 손으로 안 넣는다. 지도에서 "검은 점(책상·의자)이 거의 없는 줄" = 복도로 본다.
# 먼저 Nav2(지도+위치)를 켜 두고 실행: python3 patrol.py

import math
import os
import signal

import numpy as np
import rclpy
from rclpy.signals import SignalHandlerOptions
from rclpy.qos import QoSProfile, DurabilityPolicy
from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav_msgs.msg import OccupancyGrid, Path
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult

# ===== 설정 =====
WALL = 0.5         # 방 벽에서 이만큼(m) 안쪽만 본다 (복도 끝도 벽에서 이만큼 떨어진 곳)
NOISE = 1          # 한 줄에 검은 점이 이 개수 이하면 빈 줄로 본다 (지도 잡음 무시). 복도를 못 찾으면 올리기
MIN_GAP = 0.25     # 빈 줄이 이 폭(m) 이상 이어져야 복도로 본다
SPACE = 0.6        # 같은 쪽 복도끼리 이보다(m) 가까우면 하나만 남긴다
THICK = 2          # 지도의 벽을 몇 칸(1칸 5cm) 두껍게 볼지 (벽 틈으로 방 밖까지 새는 것 막기)
STEP = 0.5         # 선 위에 이 간격(m)마다 지나갈 점을 찍는다
TURN_FIRST = 60    # 다음 선이 이 각도(도)보다 옆·뒤면 제자리에서 먼저 돈다
LAPS = 1           # 몇 바퀴 돌지
SPEED = 0.2        # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0   # 최대 회전 속도 (rad/s)
# ================

robot = {'x': None, 'y': None, 'yaw': 0.0}   # 내 위치 (amcl이 알려줌)
grid = {}                                     # 지도 (map_server가 알려줌)


def on_pose(msg):
    p = msg.pose.pose
    robot['x'], robot['y'] = p.position.x, p.position.y
    robot['yaw'] = 2 * math.atan2(p.orientation.z, p.orientation.w)


def on_map(msg):
    grid['msg'] = msg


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


# True가 이어지는 구간들 → [(시작 m, 끝 m), ...]   (lo: 첫 칸의 좌표, res: 칸 크기)
def runs(empty, lo, res):
    out, s = [], None
    for k, e in enumerate(list(empty) + [False]):   # 끝에 False를 붙여 마지막 구간도 닫히게
        if e and s is None:
            s = k
        if not e and s is not None:
            out.append((lo + s * res, lo + (k - 1) * res))
            s = None
    return out


# 지도에서 가운데 통로 x와 가로 복도들 [(y, 복도 끝 x), ...]를 찾는다
def find_route(msg, sx, sy):
    res = msg.info.resolution
    ox, oy = msg.info.origin.position.x, msg.info.origin.position.y
    g = np.array(msg.data).reshape(msg.info.height, msg.info.width)   # g[행=y, 열=x]
    # map_server는 "모르는 곳"(회색)도 빈칸 0으로 읽는다 → 빈칸 대신 "벽이 아닌 곳"으로 본다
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
    print(f'방 안쪽: x {x0:.2f} ~ {x1:.2f}, y {y0:.2f} ~ {oy + r1 * res:.2f}')

    # 3) 가운데 통로: 세로로 검은 점이 거의 없는 가장 넓은 구간의 가운데
    a, b = max(runs(box.sum(axis=0) <= NOISE, x0, res), key=lambda gap: gap[1] - gap[0])
    mid = (a + b) / 2
    cm = int((mid - x0) / res)

    # 4) 가로 복도: 통로 양쪽 따로, 가로로 검은 점이 거의 없는 구간의 가운데
    lanes = []
    for part, end in ((box[:, :cm], x0), (box[:, cm:], x1)):
        last = None
        for lo, hi in runs(part.sum(axis=1) <= NOISE, y0, res):
            y = hi if hi > oy + (r1 - 0.5) * res else (lo + hi) / 2   # 뒷벽에 붙은 빈 구간은 벽 쪽 끝으로
            if hi - lo >= MIN_GAP and (last is None or y - last >= SPACE):   # 바로 앞 줄과 너무 붙으면 버림
                lanes.append((y, end))
                last = y
    lanes.sort()                                   # 출발점(아래 y)부터 차례로
    return mid, lanes


def face(nav, x, y):
    want = math.atan2(y - robot['y'], x - robot['x'])
    turn = (want - robot['yaw'] + math.pi) % (2 * math.pi) - math.pi
    if abs(math.degrees(turn)) > TURN_FIRST:
        nav.spin(spin_dist=turn)
        while not nav.isTaskComplete():
            rclpy.spin_once(nav, timeout_sec=0.1)   # 도는 동안에도 내 위치 받기


def line(nav, a, b):
    face(nav, *b)
    n = max(1, int(math.dist(a, b) / STEP))
    deg = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
    poses = [make_goal(nav, a[0] + (b[0] - a[0]) * k / n,
                            a[1] + (b[1] - a[1]) * k / n, deg) for k in range(1, n + 1)]
    nav.goThroughPoses(poses)
    while not nav.isTaskComplete():
        rclpy.spin_once(nav, timeout_sec=0.1)       # 가는 동안에도 내 위치 받기
    return nav.getResult() == TaskResult.SUCCEEDED


def main():
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, signal.default_int_handler)

    nav = BasicNavigator()
    nav.create_subscription(PoseWithCovarianceStamped, '/amcl_pose', on_pose, 10)
    # 지도는 처음에 한 번만 보내 주므로 "지난 것도 받기"(TRANSIENT_LOCAL)로 받는다
    latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    nav.create_subscription(OccupancyGrid, '/map', on_map, latched)
    route_pub = nav.create_publisher(Path, '/patrol_route', latched)
    try:
        nav.waitUntilNav2Active()
        os.system(f'ros2 param set /velocity_smoother max_velocity "[{SPEED}, 0.0, {TURN_SPEED}]"')

        while robot['x'] is None or 'msg' not in grid:   # 위치와 지도가 올 때까지
            rclpy.spin_once(nav, timeout_sec=0.5)

        mid, lanes = find_route(grid['msg'], robot['x'], robot['y'])
        print(f'가운데 통로 x = {mid:.2f}')
        for y, end in lanes:
            print(f'  복도 y = {y:.2f}, 끝 x = {end:.2f}')

        here = (robot['x'], robot['y'])
        lanes = [l for l in lanes if abs(l[0] - here[1]) >= SPACE]   # 출발 줄 높이는 빼기 (출발하면서 지나감)
        route = [(mid, here[1])]                          # 출발 줄 따라 곧장 통로로 (이미 그쪽을 봄)
        # 복도마다: 통로 → 복도 끝 → 통로 (출발 줄에서 가까운 복도부터)
        for y, end in lanes:
            route += [(mid, y), (end, y), (mid, y)]
        route += [(mid, here[1]), here]                   # 통로 타고 출발 줄로 올라와 원점으로

        # 찾은 경로를 /patrol_route로 보내 둔다 → viewer.html이 받아서 그림 (나중에 켜도 받게 latched)
        path = Path()
        path.header.frame_id = 'map'
        path.poses = [make_goal(nav, x, y, 0) for x, y in [here] + route]
        route_pub.publish(path)

        for lap in range(LAPS):
            for b in route:
                if not line(nav, (robot['x'], robot['y']), b):
                    print(f'({b[0]:.2f}, {b[1]:.2f}) 못 감')
            print(f'{lap + 1}바퀴 끝, 출발점 도착')

    except KeyboardInterrupt:
        print('중단')
    finally:
        if not nav.isTaskComplete():
            nav.cancelTask()
        nav.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
