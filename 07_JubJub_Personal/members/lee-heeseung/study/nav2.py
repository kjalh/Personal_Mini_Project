import math
import signal

import rclpy
from rclpy.signals import SignalHandlerOptions
from geometry_msgs.msg import PoseStamped
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult

# 갈 곳 목록. 예: [(1.0, 0.0, 0), (0.0, 0.0, 0)]  → (x, y, 방향)
# 비어 있으면 움직이지 않는다.
ROUTE = [(10.0,0.0,0.0)]


# ---------------------------------------------------------
# make_goal: 숫자 3개를 Nav2가 아는 목적지로 바꾼다.
#   넣는 값: nav(Nav2 연결), x(m), y(m), degrees(바라볼 방향, 도)
#   나오는 값: goal (목적지)
# ---------------------------------------------------------
def make_goal(nav, x, y, degrees):
    goal = PoseStamped()                                # 빈 목적지 상자
    goal.header.frame_id = 'map'                        # 지도 기준 좌표
    goal.header.stamp = nav.get_clock().now().to_msg()  # 지금 시각
    goal.pose.position.x = float(x)                     # 앞뒤 위치
    goal.pose.position.y = float(y)                     # 좌우 위치
    half = math.radians(degrees) / 2                    # 도 → 라디안, 절반
    goal.pose.orientation.z = math.sin(half)            # 방향 (정해진 공식)
    goal.pose.orientation.w = math.cos(half)            # 방향 (정해진 공식)
    return goal


# ---------------------------------------------------------
# go: 한 지점까지 간다. 회피는 Nav2가 라이다로 한다.
#   넣는 값: nav, x, y, degrees
#   나오는 값: True(도착) / False(못 감)
# ---------------------------------------------------------
def go(nav, x, y, degrees):
    if not nav.goToPose(make_goal(nav, x, y, degrees)):  # 가라고 부탁
        return False                                     # Nav2가 거절함
    while not nav.isTaskComplete():                      # 끝날 때까지
        pass                                             # 기다리기
    return nav.getResult() == TaskResult.SUCCEEDED       # 도착했으면 True


# ---------------------------------------------------------
# wait_ready: 출발 준비가 될 때까지 기다린다.
#   넣는 값: nav
#   나오는 값: 없음
# ---------------------------------------------------------
def wait_ready(nav):
    while not nav.initial_pose_received:          # 내 위치를 아직 모르면
        rclpy.spin_once(nav, timeout_sec=0.5)     # 위치 소식 받기
    nav.waitUntilNav2Active()                     # Nav2가 켜질 때까지


# ---------------------------------------------------------
# main: 준비하고, ROUTE를 순서대로 돌고, 안전하게 끝낸다.
#   넣는 값: 없음
#   나오는 값: 없음
# ---------------------------------------------------------
def main():
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)  # ROS2 쓸 준비
    for s in (signal.SIGTERM, signal.SIGHUP):                   # 종료 신호, 창 닫힘도
        signal.signal(s, signal.default_int_handler)            # Ctrl+C처럼 처리
    nav = BasicNavigator()                        # Nav2와 연결
    try:
        wait_ready(nav)                           # 준비 기다리기
        for x, y, degrees in ROUTE:               # 지점을 하나씩
            if not go(nav, x, y, degrees):        # 못 갔으면
                print('못 감')
                break                             # 그만
    except KeyboardInterrupt:                     # Ctrl+C
        print('중단')
    finally:                                      # 어떻게 끝나도 실행
        if not nav.isTaskComplete():              # 아직 가는 중이면
            nav.cancelTask()                      # 취소
        nav.destroy_node()                        # 노드 없애기
        rclpy.shutdown()                          # ROS2 사용 끝


# 이 파일을 직접 실행하면 main을 시작한다.
if __name__ == '__main__':
    main()