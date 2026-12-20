# 줍줍 순찰 로봇: 서버가 준 점들을 복도를 따라 돌고 집으로 온다 (복도 찾기는 12-03 patrol.py, 나머지는 12-04 patrol.py와 같다).
# 실행 (로봇, re_jubjub 폴더가 있는 곳에서):
#   창 1: python3 -m re_jubjub.lidar_watchdog
#   창 2: export ROBOT_SERVER_URL=... ROBOT_ID=... ROBOT_TOKEN=...   그다음  python3 -m re_jubjub.main
# Nav2가 이미 켜져 있으면 그걸 쓰고, 없으면 이 코드가 켜고 끈다. 앱 자동 실행은 켜 둔 채로 한다.

import asyncio
import os
import signal
import subprocess
import time

import rclpy
from rclpy.signals import SignalHandlerOptions

from .jubjub_manager import JubjubManager
from .navigator import Navigator
from .robot_inputs import RobotInputs
from .server import Server

# ===== 설정 =====
MAP = '/home/ubuntu/jubjub-maps/room_04/map.yaml'
NAV2_LOG = '/home/ubuntu/nav2.log'   # Nav2 출력은 화면 대신 여기에 쌓인다
SPEED = 0.2           # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0      # 최대 회전 속도 (rad/s)
# ================

# 12-04 patrol.py와 같은 Nav2 켜기 명령
NAV2 = ['ros2', 'launch', '/home/ubuntu/ros2_ws/src/navigation/launch/include/bringup.launch.py',
        f'map:={MAP}', 'params_file:=/home/ubuntu/ros2_ws/src/navigation/config/nav2_params.yaml',
        'namespace:=/', 'use_namespace:=false', 'autostart:=true', 'use_teb:=true', 'use_sim_time:=false']


async def spin_ros(node):   # ROS 콜백(센서 값, Nav2 답)을 asyncio 안에서 계속 받는다
    while rclpy.ok():
        rclpy.spin_once(node, timeout_sec=0.01)
        await asyncio.sleep(0)


def nav2_running(node):   # 다른 데서 켠 Nav2가 있으면 True (ROS에 bt_navigator가 보이는지)
    time.sleep(3)         # 켜자마자는 다른 노드가 아직 안 보여서 잠깐 기다린다
    return 'bt_navigator' in node.get_node_names()


async def run(inputs, navigator, manager, server):   # 준비되면 서버에 붙고 서버 명령을 처리한다
    print('위치, 배터리, Nav2 기다리는 중...')
    while True:   # 12-04 patrol.py의 waitUntilNav2Active
        await asyncio.sleep(1.0)
        if inputs.ready() and navigator.ready():
            break
        if inputs.position is None:
            inputs.set_initial_pose()   # 1초 지나도 위치를 모르면 지도 원점 (0, 0)에 있다고 알려 준다
    speed = await asyncio.create_subprocess_exec(   # Nav2 최대 속도를 바꾼다 (12-04 patrol.py와 같음)
        'ros2', 'param', 'set', '/velocity_smoother', 'max_velocity', f'[{SPEED}, 0.0, {TURN_SPEED}]')
    if await speed.wait() != 0:
        print('속도를 못 바꿈. Nav2 설정 속도로 간다')
    server.start(manager.status)   # 연결, hello, 2초마다 status, 이벤트 다시 보내기는 server.py 스레드가 한다
    print('준비 끝. 서버 명령 기다리는 중')
    await manager.command_loop()


async def main():
    server = Server(os.environ['ROBOT_SERVER_URL'], int(os.environ['ROBOT_ID']), os.environ['ROBOT_TOKEN'])
    # Ctrl+C나 창 닫기가 오면 아래 finally에서 로봇을 먼저 세우고 Nav2를 끈다.
    # rclpy가 Ctrl+C로 ROS를 먼저 꺼 버리면 Nav2에 취소를 못 보내서 끈다 (12-04 patrol.py와 같음)
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    inputs = RobotInputs()
    navigator = Navigator(inputs)
    manager = JubjubManager(server, navigator, inputs)
    stop = asyncio.Event()
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(s, stop.set)
    nav2 = None
    if nav2_running(inputs):
        print('이미 켜진 Nav2를 씀')
    else:
        print('Nav2 켜는 중... (출력:', NAV2_LOG + ')')
        # 새 세션으로 켠다: Ctrl+C가 Nav2에 바로 가지 않게 (로봇을 먼저 세우고 끈다)
        nav2 = subprocess.Popen(NAV2, stdout=open(NAV2_LOG, 'w'), stderr=subprocess.STDOUT, start_new_session=True)
    spin = asyncio.create_task(spin_ros(inputs))
    work = asyncio.create_task(run(inputs, navigator, manager, server))
    tasks = [spin, work, asyncio.create_task(stop.wait())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)   # 보통은 Ctrl+C
        for t in done:
            t.result()   # 에러로 끝났으면 여기서 다시 올린다
    finally:
        manager.shutdown()   # 새 명령은 거절하고, 지금 순찰은 집에 안 가고 멈춘다
        work.cancel()        # 명령 처리부터 멈춘다 (ROS는 정리가 끝날 때까지 계속 돈다)
        await asyncio.gather(work, return_exceptions=True)
        patrol = manager.patrol_task
        try:
            await asyncio.wait_for(navigator.cancel(), 6.0)   # 로봇을 세운다
            await asyncio.wait_for(navigator.idle.wait(), 10.0)
            if patrol and not patrol.done():
                await asyncio.wait_for(asyncio.shield(patrol), 15.0)
        except Exception as e:
            print('멈췄는지 확인 못 함. 로봇이 섰는지 직접 확인!', repr(e))
        rest = tasks + ([patrol] if patrol else [])
        for t in rest:
            t.cancel()
        await asyncio.gather(*rest, return_exceptions=True)
        inputs.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        if nav2:
            print('Nav2 끄는 중...')
            nav2.send_signal(signal.SIGINT)   # 로봇을 세운 뒤 Nav2도 끈다
            nav2.wait()


if __name__ == '__main__':
    asyncio.run(main())
