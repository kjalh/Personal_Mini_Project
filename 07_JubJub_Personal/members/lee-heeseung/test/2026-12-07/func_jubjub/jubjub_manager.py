# [순찰 판단] 서버 명령 처리, LAPS바퀴 순찰·귀가·정지, 센서 이상 대기
# 역할 분담: 목적지·순서(seq)는 서버가 지정 → 점 사이의 복도 경로·회전·장애물 회피는 로봇(navigator+Nav2)이 결정
# 경로 3종: patrol_route(빨강·전체 예정, 시작 1회) / patrol_plan(파랑·눈앞 회피, 최대 1초) / patrol_trail(초록·지나온 길, 0.2m마다)

import asyncio
import math
import time
import traceback

# ===== 설정 =====
LAPS = 1            # 순찰 바퀴 수 (도착 보고는 첫 바퀴만 전송)
SENSOR_WAIT = 15.0  # 센서 끊김 시 제자리 대기 시간 (초)
# ================


def read_route(d):   # 서버가 준 집·순찰 점 좌표 검사 후 순번대로 정렬
    def num(v):
        v = float(v)
        if not math.isfinite(v):   # math.isfinite: 정상 숫자인지 확인 (NaN·무한대 차단)
            raise ValueError
        return v
    if type(d['patrol_id']) is not int or d['patrol_id'] <= 0:
        raise ValueError
    points = sorted((p['seq'], num(p['x']), num(p['y'])) for p in d['points'])   # sorted: 순번(seq) 오름차순 정렬
    if len({s for s, _, _ in points}) != len(points):
        raise ValueError
    return (num(d['home']['x']), num(d['home']['y'])), points


class JubjubManager:

    def __init__(self, server, navigator, inputs):
        self.server, self.navigator, self.inputs = server, navigator, inputs
        self.state = 'idle'   # idle(대기) / working(순찰중) / returning(귀가중) / error(에러정지)
        self.patrol_id = self.home = self.patrol_task = None
        self.points = []
        self.stop = self.shutting_down = False

    # ===== 1. 서버 명령 받기 · 상태 보고 =====
    def status(self):   # 서버에 2초마다 보낼 현재 상태(위치·배터리) 만들기
        if self.shutting_down:
            return None
        p, v = self.inputs.pose(), self.inputs.volt()
        if p is None or not 0 < v <= 100:
            return None
        return {'state': self.state, 'patrol_id': self.patrol_id, 'position': p, 'battery_voltage': v}

    def shutdown(self):   # 프로그램 종료 시 호출: 새 명령 거절 + 즉시 중단
        self.shutting_down = self.stop = True

    def reset(self, state):   # 순찰 정보 초기화 후 상태 변경
        self.state, self.patrol_id, self.home, self.points, self.stop = state, None, None, [], False

    async def command_loop(self):   # 0.1초마다 서버 명령 우체통 확인
        while True:
            while not self.server.commands.empty():
                try:
                    self.handle(self.server.commands.get())
                except Exception:
                    traceback.print_exc()   # traceback.print_exc: 에러 내용을 화면에 출력 (프로그램은 계속 실행)
            await asyncio.sleep(0.1)

    def answer(self, c, ok, reason=None):   # 명령 수락/거절 답장(ACK) 전송
        print('명령', c['type'], '수락' if ok else '거절: ' + reason)
        return self.server.ack(c, ok, reason)

    def handle(self, c):   # 순찰 시작/정지 명령 검사 후 수락·거절 답장 및 출발
        d = c['data']
        if c['type'] == 'patrol_stop':
            if self.patrol_id is None or d.get('patrol_id') != self.patrol_id:
                return self.answer(c, False, 'no_active_patrol')
            self.stop = True
            return self.answer(c, True)
        reason = ('shutting_down' if self.shutting_down else
                  'already_working' if self.state != 'idle' else
                  'navigation_not_ready' if not self.navigator.ready() else
                  'map_pose_lidar_or_battery_not_ready' if self.problem() else None)
        if reason:
            return self.answer(c, False, reason)
        try:
            home, points = read_route(d)
        except (KeyError, TypeError, ValueError):
            return self.answer(c, False, 'invalid_patrol_route')
        if not self.answer(c, True):
            print('연결이 끊겨 답을 못 보냄. 출발 안 함')
            return
        self.state, self.patrol_id, self.home, self.points, self.stop = 'working', d['patrol_id'], home, points, False
        self.patrol_task = asyncio.create_task(self.run_patrol())   # create_task: 순찰을 백그라운드 작업으로 시작
        self.patrol_task.add_done_callback(self._patrol_done)       # add_done_callback: 작업 종료 시 자동 실행 함수 등록

    # ===== 2. 순찰 진행 · 귀가 · 정지 =====
    async def run_patrol(self):   # 점들을 LAPS바퀴 돌고 집으로 복귀
        route = self.navigator.plan([(x, y) for _, x, y in self.points] + [self.home])   # 서버 점들 사이에 복도 코너를 끼워 전체 예정 경로 생성
        self.inputs.show_route(route)                                                     # viewer.html 빨간선(/patrol_route) 표시
        self.server.path('patrol_route', self.patrol_id, route)                           # 서버(앱)에도 전체 예정 경로 1회 전송
        print(f'순찰 {self.patrol_id} 시작: 점 {len(self.points)}개, {LAPS}바퀴')
        try:
            for lap in range(LAPS):
                for seq, x, y in self.points:
                    result = await self.go((x, y))
                    if self.shutting_down:
                        return
                    if result == 'sensor':
                        return self.halt('device_failure')
                    if result in ('stop', 'battery'):
                        return await self.go_home('stopped' if result == 'stop' else 'aborted')
                    print(f'점 {seq} 도착' if result == 'arrived' else f'점 {seq} ({x:.2f}, {y:.2f}) 못 감')
                    if lap == 0:   # 지점 도착/실패 보고는 첫 바퀴만 전송
                        data = {'patrol_id': self.patrol_id, 'seq': seq, 'result': 'arrived'}
                        if result == 'failed':
                            data.update(result='skipped', reason='navigation_failed')
                        self.server.event('point_arrived', data)
                print(f'{lap + 1}바퀴 끝')
            await self.go_home('completed')
        except Exception:
            traceback.print_exc()
            if not self.shutting_down and self.state == 'working' and self.navigator.ready():
                try:
                    return await self.go_home('aborted')
                except Exception:
                    traceback.print_exc()
            self.halt('device_failure', 'Patrol failed')

    async def go_home(self, end):   # 집으로 복귀 (최대 2회 시도 후 순찰 종료 보고)
        if self.shutting_down:
            return
        self.state = 'returning'
        print('집으로 감:', end)
        for _ in range(2):
            result = await self.go(self.home, home=True)
            if self.shutting_down:
                return
            if result == 'sensor':
                return self.halt('device_failure')
            if result == 'arrived':
                self.server.path('patrol_plan', self.patrol_id, [])   # 순찰 종료 시 앱의 파란선 지우기
                self.server.event('patrol_end', {'patrol_id': self.patrol_id, 'result': end})
                print('집 도착, 순찰 끝')
                return self.reset('idle')
        self.halt('return_failed', 'Navigation to home failed twice')

    def halt(self, code, detail=None):   # 고장 시 서버에 에러 보고 후 안전 정지
        detail = detail or 'No data: ' + ', '.join(self.inputs.broken())
        p = self.inputs.last_position
        if self.patrol_id is not None:
            self.server.path('patrol_plan', self.patrol_id, [])
        self.server.event('error', {'code': code, 'patrol_id': self.patrol_id, 'action': 'stopped',
                                    'position': {'x': p['x'], 'y': p['y']}, 'detail': detail})
        print('정지:', code, detail)
        self.reset('error')

    def _patrol_done(self, task):   # 순찰 작업이 예외로 끝났을 때 에러 상태로 전환
        if not task.cancelled() and task.exception():
            traceback.print_exception(task.exception())   # print_exception: 발생한 예외 상세 출력
            self.state = 'error'

    # ===== 3. 한 점 이동 · 센서 대기 · 이상 체크 =====
    def problem(self, home=False, battery=True):   # 멈춰야 할 이유 반환 (정상이면 None)
        if self.inputs.broken():
            return 'sensor'
        if not home and self.stop:
            return 'stop'
        if not home and battery and self.inputs.battery_low():
            return 'battery'
        return None

    async def wait_sensor(self):   # 센서 끊김 시 최대 15초 대기. 돌아오면 True
        print('센서 끊김, 기다리는 중:', ', '.join(self.inputs.broken()))
        end = time.monotonic() + SENSOR_WAIT   # time.monotonic: 시계 변경 영향 없는 경과 시간 타이머(초)
        while time.monotonic() < end:
            if self.shutting_down:
                return False
            if not self.inputs.broken():
                print('센서 돌아옴, 다시 출발')
                return True
            await asyncio.sleep(0.5)
        return False

    async def go(self, xy, home=False):   # xy까지 이동 (0.1초마다 경로 기록·이상 감시)
        while True:
            why = self.problem(home)
            if not why:
                task = asyncio.create_task(self.navigator.go_to(*xy))
                while not task.done():
                    await asyncio.wait({task}, timeout=0.1)   # 최대 0.1초씩 끊어 기다리며 중간에 센서·경로 확인
                    if self.inputs.add_trail():
                        self.server.path('patrol_trail', self.patrol_id, self.inputs.trail)
                    if (plan := self.inputs.take_plan()) is not None:
                        self.server.path('patrol_plan', self.patrol_id, plan)
                    why = self.problem(home, battery=False)
                    if why and not task.done():
                        print('가던 길 취소:', why)
                        await self.navigator.cancel()
                        await asyncio.wait_for(asyncio.shield(task), 10.0)   # 취소 후 멈출 때까지 최대 10초 대기
                        break
                else:
                    why = 'arrived' if task.result() else 'failed'
            if why != 'sensor' or not await self.wait_sensor():
                return why
