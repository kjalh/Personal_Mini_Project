# 순회 주행: 검은 선(가로줄 5개 + 가운데 세로줄) 위로만 돌고 원점(오른쪽 위)으로 돌아온다.
# 원점에서 위 줄 따라 왼쪽을 보고 SLAM을 시작했다고 본다 → 지도 +x = 왼쪽, +y = 아래쪽
# 먼저 Nav2(지도+위치)를 켜 두고 실행: python3 patrol.py

import math
import os                                         # 터미널 명령 실행용
# import subprocess                               # os 대신 권장 방식 (아래 subprocess.run과 같이 쓰기)
import signal

import rclpy
from rclpy.signals import SignalHandlerOptions
from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult

# ===== 설정 (임시값. SLAM 지도 만든 뒤 RViz에서 보이는 좌표로 바꾸기) =====
LEFT, MID, RIGHT = 4.6, 2.3, 0.0               # 가로줄 왼쪽 끝 / 세로줄 / 오른쪽 끝(원점)의 x (m)
ROWS = [0.0, 0.40, 0.84, 1.24, 1.56]          # 가로줄들의 y (m), 위 줄부터 아래 줄 순서 (위 줄에서 아래로 잰 거리)
STEP = 0.5         # 선 위에 이 간격(m)마다 지나갈 점을 찍는다 (촘촘할수록 선에 붙어 감)
TURN_FIRST = 60    # 다음 선이 이 각도(도)보다 옆·뒤면 제자리에서 먼저 돈다 (카메라·라이다는 앞만 봄)
LAPS = 1           # 몇 바퀴 돌지
SPEED = 0.2        # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0   # 최대 회전 속도 (rad/s, 1.0 = 1초에 약 57도)
# ================

robot = {'x': None, 'y': None, 'yaw': 0.0}   # 내 위치 (amcl이 알려줌)


# amcl이 위치를 보낼 때마다 자동으로 불려서 robot에 적는다
def on_pose(msg):
    p = msg.pose.pose  # 위치와 자세 정보
    robot['x'], robot['y'] = p.position.x, p.position.y
    robot['yaw'] = 2 * math.atan2(p.orientation.z, p.orientation.w)   # 방향 (라디안)
    # orientation: 회전 상태 (쿼터니언 z, w로 들어옴)
    # math.atan2(y, x): 원점에서 (x, y)를 바라보는 각도 (라디안). y가 먼저!
    # 예시)
    # math.atan2(1, 1)  # π/4 라디안 = 45도
    # math.atan2(1, 0)  # π/2 라디안 = 90도


# (x, y, 도) → Nav2 목적지   (nav2.py와 같음)
def make_goal(nav, x, y, degrees):
    # 목표 위치·방향·기준 좌표계·시간을 담는 정해진 형식의 데이터 상자
    goal = PoseStamped()
    # 목표 좌표를 지도(map) 기준으로 해석
    goal.header.frame_id = 'map'
    # nav.get_clock(): ROS 시계 / to_msg(): 시간을 ROS 메시지 형식으로 변환
    goal.header.stamp = nav.get_clock().now().to_msg()
    goal.pose.position.x = float(x)
    goal.pose.position.y = float(y)
    # 도 → 쿼터니언 (바닥에서 도는 것만 쓰니 z, w만 채움)
    half = math.radians(degrees) / 2
    goal.pose.orientation.z = math.sin(half)
    goal.pose.orientation.w = math.cos(half)
    return goal


# 꼭짓점 순서 (선이 꺾이는 자리. 0.5m 간격 점은 line()에서 찍음)
def make_route():
    start = ROWS[0]
    route = [(LEFT, start), (MID, start)]                 # 원점에서 위 줄
    for y in ROWS[1:]:                                    # 세로줄 타고 한 줄씩 아래로
        route += [(MID, y), (RIGHT, y), (LEFT, y), (MID, y)]
    route += [(MID, start), (RIGHT, start)]               # 세로줄 타고 올라와 원점으로
    return route


# 목표가 옆·뒤에 있으면 제자리에서 돌아 앞을 보게 한다.
def face(nav, x, y):
    # 현재 위치에서 목표를 바라보는 방향 각도
    want = math.atan2(y - robot['y'], x - robot['x'])
    # 지금 방향에서 목표 방향까지 얼마나 회전할지
    turn = (want - robot['yaw'] + math.pi) % (2 * math.pi) - math.pi   # -180~180도로
    if abs(math.degrees(turn)) > TURN_FIRST:
        nav.spin(spin_dist=turn)
        while not nav.isTaskComplete():   # 회전이 끝날 때까지 기다림
            pass


# a → b 직선을 STEP 간격 점들로 나눠 그 점들을 지나간다. 도착하면 True
def line(nav, a, b):
    face(nav, *b)
    # math.dist: 두 점 사이 거리
    n = max(1, int(math.dist(a, b) / STEP))               # 몇 조각으로 나눌지 (최소 1)
    # a에서 b로 가는 방향 (math.degrees: 라디안 -> 도)
    deg = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))   # 선 방향
    # 직선 위에 점들을 차례로 만든다: 시작 위치 + 전체 이동량 × 진행 비율(k/n)
    poses = [make_goal(nav, a[0] + (b[0] - a[0]) * k / n,
                            a[1] + (b[1] - a[1]) * k / n, deg) for k in range(1, n + 1)]
    # goThroughPoses: 점들을 멈추지 않고 순서대로 지나가게 요청
    nav.goThroughPoses(poses)
    while not nav.isTaskComplete():   # 도착할 때까지 기다림
        pass
    # getResult: 작업이 어떻게 끝났는지
    # TaskResult.SUCCEEDED: "성공"을 뜻하는 값. 결과가 이거랑 같으면 True
    return nav.getResult() == TaskResult.SUCCEEDED


def main():
    # ROS 2 파이썬 기능을 사용할 수 있도록 초기화
    # SignalHandlerOptions.NO: Ctrl+C를 rclpy가 아니라 파이썬이 받게 함
    # 안 그러면 ROS 연결이 먼저 끊겨서 finally의 cancelTask()를 못 보냄 → 로봇이 계속 감
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    # kill(SIGTERM)이나 터미널/SSH 끊김(SIGHUP)도 Ctrl+C처럼 처리 → finally에서 로봇 정지
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, signal.default_int_handler)

    # 로봇에게 이동·회전 명령을 보낼 내비게이션 객체
    nav = BasicNavigator()
    # create_subscription: 특정 토픽으로 들어오는 메시지를 받도록 등록
    # PoseWithCovarianceStamped: 받을 메시지 형식
    # /amcl_pose: 받을 토픽 이름
    # on_pose: 받으면 실행할 함수
    # 10: 대기 메시지를 보관할 큐 크기
    nav.create_subscription(PoseWithCovarianceStamped, '/amcl_pose', on_pose, 10)
    try:
        # 내비게이션 시스템 Nav2가 준비될 때까지 기다림
        nav.waitUntilNav2Active()
        # 터미널 명령으로 Nav2 최대 속도 설정 [앞뒤, 옆, 회전]
        os.system(f'ros2 param set /velocity_smoother max_velocity "[{SPEED}, 0.0, {TURN_SPEED}]"')
        # subprocess.run(['ros2', 'param', 'set', '/velocity_smoother', 'max_velocity',
        #                 f'[{SPEED}, 0.0, {TURN_SPEED}]'])         # 위 os.system과 같은 일 (권장 방식)

        while robot['x'] is None:                         # amcl이 첫 위치를 줄 때까지 기다리기
            rclpy.spin_once(nav, timeout_sec=0.5)

        here = (robot['x'], robot['y'])                   # 출발점 = 지금 위치

        # 공간을 몇 번 돌건지
        for lap in range(LAPS):                           # 한 바퀴 끝 = 원점
            for b in make_route():
                if not line(nav, here, b):
                    print(f'{b} 못 감')
                here = b                                  # 다음 선의 출발점 = 방금 도착한 꼭짓점
            print(f'{lap + 1}바퀴 끝, 원점 도착')

    except KeyboardInterrupt:
        print('중단')
    finally:
        if not nav.isTaskComplete():                      # 아직 가는 중이면
            nav.cancelTask()                              # 주행 취소 → 로봇 정지
        nav.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
