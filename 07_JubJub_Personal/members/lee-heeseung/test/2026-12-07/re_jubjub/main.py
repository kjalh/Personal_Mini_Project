# 줍줍 순찰 로봇 (모듈 버전): 라이다 감시·Nav2(금지구역)·복도 순찰·서버 연동을 창 1개로 실행한다.
# 실행 (로봇):
#   export ROBOT_SERVER_URL=... ROBOT_ID=... ROBOT_TOKEN=...
#   python3 -m re_jubjub.main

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
NAV2_LOG = '/home/ubuntu/nav2.log'
SPEED = 0.2         # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0    # 최대 회전 속도 (rad/s)
# ================

KEEPOUT_MASK = os.path.join(os.path.dirname(MAP), 'keepout.yaml')
KEEPOUT_LAUNCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'nav2_keepout.launch.py')
NAV2 = ['ros2', 'launch', '/home/ubuntu/ros2_ws/src/navigation/launch/include/bringup.launch.py',
        f'map:={MAP}', 'params_file:=/home/ubuntu/ros2_ws/src/navigation/config/nav2_params.yaml',
        'namespace:=/', 'use_namespace:=false', 'autostart:=true', 'use_teb:=true', 'use_sim_time:=false']


def start_nav2(node):   # Nav2가 없으면 켠다 (keepout.yaml이 있으면 금지구역 포함 실행)
    time.sleep(3)
    if 'bt_navigator' in node.get_node_names():
        print('이미 켜진 Nav2를 씀')
        return None
    if os.path.exists(KEEPOUT_MASK) and os.path.exists(KEEPOUT_LAUNCH):
        cmd = ['ros2', 'launch', KEEPOUT_LAUNCH, f'map:={MAP}', f'mask:={KEEPOUT_MASK}']
        print('Nav2(금지구역) 켜는 중... (출력:', NAV2_LOG + ')')
    else:
        cmd = NAV2
        print('Nav2 켜는 중... (출력:', NAV2_LOG + ')')
    with open(NAV2_LOG, 'w') as log:
        return subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


async def spin_ros(node):
    while rclpy.ok():
        rclpy.spin_once(node, timeout_sec=0.01)
        await asyncio.sleep(0)


async def main():
    server = Server(os.environ['ROBOT_SERVER_URL'], int(os.environ['ROBOT_ID']), os.environ['ROBOT_TOKEN'])
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    inputs = RobotInputs()
    navigator = Navigator(inputs)
    manager = JubjubManager(server, navigator, inputs)

    stop = asyncio.Event()
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(s, stop.set)

    nav2 = start_nav2(inputs)

    async def work():
        print('위치, 배터리, Nav2 기다리는 중...')
        while not (manager.status() and navigator.ready()):
            await asyncio.sleep(1.0)
            if inputs.pose() is None:
                inputs.set_initial_pose()
        p = await asyncio.create_subprocess_exec(
            'ros2', 'param', 'set', '/velocity_smoother', 'max_velocity', f'[{SPEED}, 0.0, {TURN_SPEED}]')
        if await p.wait() != 0:
            print('속도를 못 바꿈. Nav2 설정 속도로 간다')
        server.start(manager.status)
        print('준비 끝. 서버 명령 기다리는 중')
        await manager.command_loop()

    spin = asyncio.create_task(spin_ros(inputs))
    loop_task = asyncio.create_task(work())
    stopper = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait([spin, loop_task, stopper], return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()
    finally:
        manager.shutdown()
        loop_task.cancel()
        await asyncio.gather(loop_task, return_exceptions=True)
        patrol = manager.patrol_task
        try:
            await asyncio.wait_for(navigator.cancel(), 6.0)
            await asyncio.wait_for(navigator.idle.wait(), 10.0)
            if patrol and not patrol.done():
                await asyncio.wait_for(asyncio.shield(patrol), 15.0)
        except Exception as e:
            print('멈췄는지 확인 못 함. 로봇이 섰는지 직접 확인!', repr(e))
        rest = [spin, stopper] + ([patrol] if patrol else [])
        for t in rest:
            t.cancel()
        await asyncio.gather(*rest, return_exceptions=True)
        inputs.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        if nav2:
            print('Nav2 끄는 중...')
            nav2.send_signal(signal.SIGINT)
            nav2.wait()


if __name__ == '__main__':
    asyncio.run(main())
