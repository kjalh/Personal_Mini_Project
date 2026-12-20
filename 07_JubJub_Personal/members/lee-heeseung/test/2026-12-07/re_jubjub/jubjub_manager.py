# 순찰 상태·판단: 서버 명령 처리, LAPS바퀴 순찰, 이상 시 대기·귀가·정지.

import asyncio
import math
import time
import traceback

# ===== 설정 =====
LAPS = 1            # 순찰 바퀴 수 (point_arrived는 첫 바퀴만 전송)
SENSOR_WAIT = 15.0  # 센서 끊김 시 제자리 대기 시간(초)
# ================


def read_route(d):   # 서버 데이터 → home (x, y), points [(seq, x, y), ...]
    def num(v):
        v = float(v)
        if not math.isfinite(v):
            raise ValueError
        return v
    if type(d['patrol_id']) is not int or d['patrol_id'] <= 0:
        raise ValueError
    points = sorted((p['seq'], num(p['x']), num(p['y'])) for p in d['points'])
    if len({s for s, _, _ in points}) != len(points):
        raise ValueError
    return (num(d['home']['x']), num(d['home']['y'])), points


class JubjubManager:
    def __init__(self, server, navigator, inputs):
        self.server, self.navigator, self.inputs = server, navigator, inputs
        self.state = 'idle'   # idle / working / returning / error
        self.patrol_id = self.home = self.patrol_task = None
        self.points = []
        self.stop = self.shutting_down = False

    def status(self):   # server.py 스레드에서 hello·2초마다 호출
        if self.shutting_down:
            return None
        p, v = self.inputs.pose(), self.inputs.volt()
        if p is None or not 0 < v <= 100:
            return None
        return {'state': self.state, 'patrol_id': self.patrol_id, 'position': p, 'battery_voltage': v}

    def shutdown(self):
        self.shutting_down = self.stop = True

    def reset(self, state):
        self.state, self.patrol_id, self.home, self.points, self.stop = state, None, None, [], False

    async def command_loop(self):
        while True:
            while not self.server.commands.empty():
                try:
                    self.handle(self.server.commands.get())
                except Exception:
                    traceback.print_exc()
            await asyncio.sleep(0.1)

    def answer(self, c, ok, reason=None):
        print('명령', c['type'], '수락' if ok else '거절: ' + reason)
        return self.server.ack(c, ok, reason)

    def handle(self, c):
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
        self.patrol_task = asyncio.create_task(self.run_patrol())
        self.patrol_task.add_done_callback(self._patrol_done)

    def problem(self, home=False, battery=True):   # 멈춰야 하는 이유. 없으면 None
        if self.inputs.broken():
            return 'sensor'
        if not home and self.stop:
            return 'stop'
        if not home and battery and self.inputs.battery_low():
            return 'battery'
        return None

    async def run_patrol(self):
        route = self.navigator.plan([(x, y) for _, x, y in self.points] + [self.home])
        self.inputs.show_route(route)
        self.server.path('patrol_route', self.patrol_id, route)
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
                    if lap == 0:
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

    async def go(self, xy, home=False):   # xy까지 이동 (센서 끊김 시 SENSOR_WAIT초 대기 후 재출발)
        while True:
            why = self.problem(home)
            if not why:
                task = asyncio.create_task(self.navigator.go_to(*xy))
                while not task.done():
                    await asyncio.wait({task}, timeout=0.1)
                    if self.inputs.add_trail():
                        self.server.path('patrol_trail', self.patrol_id, self.inputs.trail)
                    why = self.problem(home, battery=False)
                    if why and not task.done():
                        print('가던 길 취소:', why)
                        await self.navigator.cancel()
                        await asyncio.wait_for(asyncio.shield(task), 10.0)
                        break
                else:
                    why = 'arrived' if task.result() else 'failed'
            if why != 'sensor':
                return why
            print('센서 끊김, 기다리는 중:', ', '.join(self.inputs.broken()))
            end = time.monotonic() + SENSOR_WAIT
            while time.monotonic() < end:
                if self.shutting_down:
                    return 'sensor'
                if not self.inputs.broken():
                    print('센서 돌아옴, 다시 출발')
                    break
                await asyncio.sleep(0.5)
            else:
                return 'sensor'

    async def go_home(self, end):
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

    def halt(self, code, detail=None):
        detail = detail or 'No data: ' + ', '.join(self.inputs.broken())
        p = self.inputs.last_position
        self.server.event('error', {'code': code, 'patrol_id': self.patrol_id, 'action': 'stopped',
                                    'position': {'x': p['x'], 'y': p['y']}, 'detail': detail})
        print('정지:', code, detail)
        self.reset('error')

    def _patrol_done(self, task):
        if not task.cancelled() and task.exception():
            traceback.print_exception(task.exception())
            self.state = 'error'
