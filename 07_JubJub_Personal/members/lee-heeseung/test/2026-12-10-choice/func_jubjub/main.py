# [실행] 창 1개로 로봇 켜기 · 준비 대기 · 안전 종료
# 실행: export ROBOT_SERVER_URL=... ROBOT_ID=... ROBOT_TOKEN=...  후  python3 -m func_jubjub.main

import asyncio
import os
import signal

import rclpy
from rclpy.signals import SignalHandlerOptions

from .jubjub_manager import JubjubManager
from .navigator import Navigator, set_speed, start_nav2, stop_nav2
from .robot_inputs import RobotInputs
from .server import Server


# ===== 1. ROS 센서 받기 · 출발 준비 =====
async def spin_ros(node):   # 센서와 Nav2 응답을 계속 받아옴
    while rclpy.ok():                       # rclpy.ok: ROS2가 아직 켜져 있는지 확인
        rclpy.spin_once(node, timeout_sec=0.01)   # spin_once: 들어온 ROS 메시지 1번 처리 (최대 0.01초 대기)
        await asyncio.sleep(0)              # sleep(0): 다른 비동기 작업(순찰·명령)에 잠깐 순서 양보


async def run(inputs, navigator, manager, server):   # 준비 완료 후 서버 연결·명령 대기
    print('위치, 배터리, Nav2 기다리는 중...')
    while not (manager.status() and navigator.ready()):
        await asyncio.sleep(1.0)            # 1초 대기 (그동안 spin_ros가 센서를 계속 받음)
        if inputs.pose() is None:
            inputs.set_initial_pose()
    await set_speed()
    server.start(manager.status)
    print('준비 끝. 서버 명령 기다리는 중')
    await manager.command_loop()


# ===== 2. 전체 조립 · 안전 종료 =====
async def main():   # 모든 부품 조립·실행 및 Ctrl+C 시 안전 종료
    # os.environ[...]: 터미널에서 export로 설정한 환경 변수 값 읽기
    server = Server(os.environ['ROBOT_SERVER_URL'], int(os.environ['ROBOT_ID']), os.environ['ROBOT_TOKEN'])
    # rclpy.init(..., NO): Ctrl+C 때 ROS가 먼저 꺼지지 않게 막음 (로봇을 먼저 세우고 직접 종료)
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    inputs = RobotInputs()
    navigator = Navigator(inputs)
    manager = JubjubManager(server, navigator, inputs)

    # asyncio.Event: 신호 깃발 / add_signal_handler: Ctrl+C·종료 신호가 오면 stop.set 실행 예약
    stop = asyncio.Event()
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(s, stop.set)

    nav2 = start_nav2(inputs)
    # asyncio.create_task: 3개 작업을 동시에 백그라운드로 실행
    spin = asyncio.create_task(spin_ros(inputs))
    work = asyncio.create_task(run(inputs, navigator, manager, server))
    stopper = asyncio.create_task(stop.wait())
    try:
        # asyncio.wait(..., FIRST_COMPLETED): 셋 중 하나라도 끝날 때까지 대기 (보통 Ctrl+C)
        done, _ = await asyncio.wait([spin, work, stopper], return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()   # 에러로 끝났으면 원인을 알 수 있게 예외를 다시 띄움
    finally:
        manager.shutdown()
        work.cancel()    # 작업 취소 요청
        # asyncio.gather(..., return_exceptions=True): 취소된 작업이 정리될 때까지 대기 (에러로 안 멈춤)
        await asyncio.gather(work, return_exceptions=True)
        patrol = manager.patrol_task
        try:
            # asyncio.wait_for: 지정 시간(초) 안에 안 끝나면 시간 초과 예외 발생
            await asyncio.wait_for(navigator.cancel(), 6.0)
            await asyncio.wait_for(navigator.idle.wait(), 10.0)
            if patrol and not patrol.done():
                # asyncio.shield: 시간 초과가 나도 안쪽 순찰 정리 작업이 도중에 강제 취소되지 않게 보호
                await asyncio.wait_for(asyncio.shield(patrol), 15.0)
        except Exception as e:
            print('멈췄는지 확인 못 함. 로봇이 섰는지 직접 확인!', repr(e))
        rest = [spin, stopper] + ([patrol] if patrol else [])
        for t in rest:
            t.cancel()
        await asyncio.gather(*rest, return_exceptions=True)
        inputs.destroy_node()   # ROS 노드 정리
        if rclpy.ok():
            rclpy.shutdown()    # ROS2 종료
        stop_nav2(nav2)


if __name__ == '__main__':
    asyncio.run(main())   # asyncio.run: 비동기 메인 함수 실행 시작
