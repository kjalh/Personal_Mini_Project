# 순찰 판단: 서버 명령을 받고, 서버 점들을 차례로 돌고, 멈출 이유가 생기면 집으로 가거나 그 자리에 선다.
# 판단 규칙은 12-04 patrol.py와 같다. Nav2 조종은 navigator.py, 센서는 robot_inputs.py, 서버 연결은 server.py가 한다.

import asyncio
import math
import time
import traceback

# ===== 설정 =====
LAPS = 1   # 서버 점들을 몇 바퀴 돌지 (point_arrived는 첫 바퀴만 보냄)
SENSOR_WAIT = 15.0   # 센서가 끊기면 이 시간(초) 동안 그 자리에서 기다린다. 돌아오면 가던 점으로 다시 간다
# ================


def num(v):   # 숫자로 바꾼다. nan, inf면 에러
    v = float(v)
    if not math.isfinite(v):
        raise ValueError
    return v


def read_route(d):   # 서버 데이터 → 집 (x, y)와 점 [(seq, x, y), ...] (seq 순서). 이상하면 에러 (12-04 patrol.py와 같음)
    if type(d['patrol_id']) is not int or d['patrol_id'] <= 0:
        raise ValueError
    points = sorted((p['seq'], num(p['x']), num(p['y'])) for p in d['points'])
    if len({seq for seq, _, _ in points}) != len(points):
        raise ValueError   # seq가 겹침
    return (num(d['home']['x']), num(d['home']['y'])), points


class JubjubManager:

    def __init__(self, server, navigator, inputs):
        self.server, self.navigator, self.inputs = server, navigator, inputs
        self.state = 'idle'          # 서버에 보내는 상태: idle / working / returning / error
        self.patrol_id = None
        self.home = None             # (x, y)
        self.points = []             # [(seq, x, y), ...]
        self.stop = False            # 서버가 멈추라고 함
        self.shutting_down = False   # 프로그램을 끄는 중
        self.patrol_task = None

    def status(self):   # server.py가 hello 때와 2초마다 자기 스레드에서 부른다. 끄는 중이거나 위치·배터리를 모르면 None
        if self.shutting_down or not self.inputs.ready():
            return None
        return {'state': self.state, 'patrol_id': self.patrol_id,
                'position': self.inputs.position, 'battery_voltage': self.inputs.battery_voltage}

    def shutdown(self):   # 프로그램을 끈다: 새 순찰은 거절하고, 지금 순찰은 집에 안 가고 멈춘다
        self.shutting_down = self.stop = True

    def reset(self, state):   # 순찰 정보를 지운다 (12-04 patrol.py와 같음)
        self.state, self.patrol_id, self.home, self.points, self.stop = state, None, None, [], False

    async def command_loop(self):   # server.py가 받은 명령을 0.1초마다 꺼내 처리한다 (스레드용 큐라 await로 못 기다림)
        while True:
            while not self.server.commands.empty():
                try:
                    self.handle(self.server.commands.get())
                except Exception:
                    traceback.print_exc()   # 명령 하나가 실패해도 다음 명령은 받는다
            await asyncio.sleep(0.1)

    def answer(self, c, ok, reason=None):   # 명령에 답(ACK)한다. 보냈으면 True
        print('명령', c['type'], '수락' if ok else '거절: ' + reason)
        return self.server.ack(c, ok, reason)

    def handle(self, c):   # 서버 명령 하나를 처리한다. 거절 이유 글은 원래 jubjub와 같다
        d = c['data']
        if c['type'] == 'patrol_stop':
            if self.patrol_id is None or d.get('patrol_id') != self.patrol_id:
                return self.answer(c, False, 'no_active_patrol')
            self.stop = True   # 순찰 쪽이 보고 가던 길을 취소하고 집으로 간다
            return self.answer(c, True)
        if self.shutting_down:
            return self.answer(c, False, 'shutting_down')
        if self.state != 'idle':
            return self.answer(c, False, 'already_working')
        if not self.navigator.ready():
            return self.answer(c, False, 'navigation_not_ready')
        if self.problem():
            return self.answer(c, False, 'map_pose_lidar_or_battery_not_ready')
        try:
            home, points = read_route(d)
        except (KeyError, TypeError, ValueError):
            return self.answer(c, False, 'invalid_patrol_route')
        if not self.answer(c, True):   # ACK를 보낸 뒤에만 출발한다
            print('연결이 끊겨 답을 못 보냄. 출발 안 함')
            return
        self.state, self.patrol_id, self.home, self.points, self.stop = 'working', d['patrol_id'], home, points, False
        self.patrol_task = asyncio.create_task(self.run_patrol())
        self.patrol_task.add_done_callback(self.patrol_done)

    def problem(self, home=False, battery=True):   # 멈춰야 하는 이유. 없으면 None (12-04 patrol.py와 같음)
        if self.inputs.broken():
            return 'sensor'     # 위치·라이다·카메라 고장 → 그 자리에 선다
        if home:
            return None         # 집에 가는 중에는 서버 정지·배터리는 안 본다
        if self.stop:
            return 'stop'       # 서버가 멈추라고 함 → 집으로
        if battery and self.inputs.battery_low():
            return 'battery'    # 배터리 부족 → 집으로
        return None

    async def run_patrol(self):   # 서버 점들을 LAPS바퀴 돌고 집으로 간다. 못 간 점은 건너뛴다
        route = self.navigator.plan([(x, y) for _, x, y in self.points] + [self.home])   # 복도 찾고 갈 길 짜기
        self.inputs.show_route(route)                                # viewer.html에 그리고
        self.server.path('patrol_route', self.patrol_id, route)      # 서버에도 보낸다
        print(f'순찰 {self.patrol_id} 시작: 점 {len(self.points)}개, {LAPS}바퀴')
        try:
            for lap in range(LAPS):
                for seq, x, y in self.points:
                    result = await self.go((x, y))
                    if result == 'sensor':
                        return self.halt('device_failure')
                    if result in ('stop', 'battery'):
                        return await self.go_home('stopped' if result == 'stop' else 'aborted')
                    print(f'점 {seq} 도착' if result == 'arrived' else f'점 {seq} ({x:.2f}, {y:.2f}) 못 감')
                    if lap == 0:   # point_arrived는 첫 바퀴만 보낸다
                        data = {'patrol_id': self.patrol_id, 'seq': seq, 'result': 'arrived'}
                        if result == 'failed':   # 못 간 점은 다시 가지 않고 건너뛴다
                            data.update(result='skipped', reason='navigation_failed')
                        self.server.event('point_arrived', data)
                print(f'{lap + 1}바퀴 끝')
            await self.go_home('completed')
        except Exception:
            traceback.print_exc()
            if not self.shutting_down and self.state == 'working' and self.navigator.ready():
                try:
                    return await self.go_home('aborted')   # 점으로 가다가 터졌으면 집으로 가 본다
                except Exception:
                    traceback.print_exc()
            self.halt('device_failure', 'Patrol failed')   # 서버에 알리고 순찰을 지운다 (순찰 번호를 쥔 채 남지 않게)

    async def go(self, xy, home=False):   # xy까지 간다. 센서가 잠깐 끊기면 기다렸다가 다시 간다
        while True:
            result = await self.move(xy, home)
            if result != 'sensor' or not await self.wait_sensor():
                return result

    async def wait_sensor(self):   # 그 자리에서 센서가 돌아오길 기다린다 → 돌아오면 True
        print('센서 끊김, 기다리는 중:', ', '.join(self.inputs.broken()))
        end = time.monotonic() + SENSOR_WAIT
        while time.monotonic() < end:
            if not self.inputs.broken():
                print('센서 돌아옴, 다시 출발')
                return True
            await asyncio.sleep(0.5)
        return False

    async def move(self, xy, home=False):   # 지금 자리에서 xy까지 간다 → 'arrived' / 'failed' / 멈춘 이유 (12-04 patrol.py의 line)
        why = self.problem(home)                       # 출발 전: 고장·정지·배터리
        if why:
            return why
        move = asyncio.create_task(self.navigator.go_to(*xy))
        while not move.done():
            await asyncio.wait({move}, timeout=0.1)
            why = self.problem(home, battery=False)    # 가는 중: 고장·정지만 본다 (배터리는 점에서 출발할 때만)
            if self.inputs.add_trail():   # 지나온 경로가 늘었으면 서버에도 보낸다 (viewer.html과 같은 때)
                self.server.path('patrol_trail', self.patrol_id, self.inputs.trail)
            if why and not move.done():
                print('가던 길 취소:', why)
                await self.navigator.cancel()
                await asyncio.wait_for(asyncio.shield(move), 10.0)   # Nav2가 멈췄다고 답할 때까지
                return why
        return 'arrived' if move.result() else 'failed'

    async def go_home(self, end):   # 집으로 간다 (못 가면 한 번 더). 도착하면 patrol_end, 끝내 못 가면 에러 (12-04 patrol.py와 같음)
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
                self.server.event('patrol_end', {'patrol_id': self.patrol_id, 'result': end})
                print('집 도착, 순찰 끝')
                return self.reset('idle')
        self.halt('return_failed', 'Navigation to home failed twice')

    def halt(self, code, detail=None):   # 그 자리에 선다: 서버에 error를 보내고 에러 상태로 (다시 켤 때까지 새 순찰 거절)
        detail = detail or 'No data: ' + ', '.join(self.inputs.broken())
        p = self.inputs.last_position   # 위치가 고장 났을 수 있어서 마지막으로 안 위치를 보낸다
        self.server.event('error', {'code': code, 'patrol_id': self.patrol_id, 'action': 'stopped',
                                    'position': {'x': p['x'], 'y': p['y']}, 'detail': detail})
        print('정지:', code, detail)
        self.reset('error')

    def patrol_done(self, task):   # 순찰 작업이 에러로 끝나면 (halt까지 실패) 에러 상태로 둔다
        if not task.cancelled() and task.exception():
            traceback.print_exception(task.exception())
            self.state = 'error'
