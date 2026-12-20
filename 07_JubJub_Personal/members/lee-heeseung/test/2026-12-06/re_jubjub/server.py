# 서버와 WebSocket으로 주고받는다. 규칙은 12-03 jubjub_robot/server_adapter.py와 같다.
#   받기: patrol_start / patrol_stop 명령, 서버의 ACK
#   보내기: hello(연결될 때), status(2초마다), ack(명령에 답), 이벤트(point_arrived, patrol_end, error),
#           경로(patrol_route: 순찰 시작 때 갈 경로, patrol_trail: 지나온 경로가 늘 때마다 전부. status처럼 ACK 없음)
# 이벤트는 서버 ACK가 올 때까지 10초마다, 다시 연결되면 바로 또 보낸다 (같은 message_id라 서버가 중복을 거름)
# 경로는 순찰 코드가 맡기기만 하고 이 파일의 스레드가 보낸다: 와이파이가 멈춰 보내기가 막혀도 순찰 코드는 안 기다린다

import json
import queue
import threading
import time
import uuid
from datetime import datetime, timezone

from websockets.sync.client import connect

STATUS_EVERY = 2.0    # 상태 보내는 간격(초)
RESEND_EVERY = 10.0   # ACK 안 온 이벤트를 다시 보내는 간격(초)
COMMANDS = ('patrol_start', 'patrol_stop')


def message(kind, data, **extra):   # 서버 메시지 모양: type, message_id, (request_id), occurred_at, data
    return {'type': kind, 'message_id': str(uuid.uuid4()), **extra,
            'occurred_at': datetime.now(timezone.utc).isoformat(), 'data': data}


class Server:

    def __init__(self, url, robot_id, token):
        self.url = url
        self.headers = {'X-Robot-Id': str(robot_id), 'Authorization': f'Bearer {token}'}
        self.commands = queue.Queue()   # 서버가 보낸 명령 → jubjub_manager가 꺼내 씀
        self.pending = {}               # ACK를 못 받은 이벤트 {message_id: 보낼 글}
        self.paths = {}                 # 순찰 코드가 맡긴 경로 {종류: 글}. listen이 보낸다 (밀리면 종류마다 마지막 것만 간다)
        self.ws = None                  # 지금 연결 (hello ACK까지 받아야 생김)
        self.status = None              # 내 상태를 돌려주는 함수 (start에서 받음)

    def start(self, status):   # 연결은 따로 도는 스레드가 맡는다
        self.status = status
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):   # 끊기면 3초 뒤 다시 연결
        while True:
            try:
                with connect(self.url, additional_headers=self.headers) as ws:
                    self.hello(ws)
                    print('서버 연결됨')
                    self.listen(ws)
            except Exception as e:
                print('서버 연결 끊김:', e)
            self.ws = None
            time.sleep(3)

    def hello(self, ws):   # 내 상태를 보내고 ACK를 기다린다. 그 사이 온 명령은 ACK 뒤에 넘긴다
        data = self.status()
        if data is None:
            raise RuntimeError('내 위치를 몰라서 hello를 못 보냄')
        msg = message('hello', {**data, 'pending_count': len(self.pending)})
        ws.send(json.dumps(msg))
        early = []
        while True:
            m = json.loads(ws.recv(timeout=10))
            if m.get('type') == 'ack' and m.get('request_id') == msg['message_id']:
                if m.get('data') != {'result': 'ok'}:
                    raise RuntimeError(f'hello 거절: {m.get("data")}')
                self.ws = ws
                for c in early:
                    self.put(c)
                return
            if m.get('type') in COMMANDS and len(early) < 100:
                early.append(m)
            else:   # 예: 서버가 이미 끝낸 순찰이면 robot_task_finished
                raise RuntimeError(f'hello 답이 이상함: {m.get("code", m.get("type"))}')

    def listen(self, ws):   # 서버 메시지를 받으면서, 때가 되면 상태와 ACK 안 온 이벤트를, 맡긴 경로는 바로 보낸다
        status_at = 0.0
        resend_at = 0.0     # 연결되자마자 한 번 다시 보낸다
        told = False        # '모르는 메시지' 에러를 이번 연결에서 찍었는지
        while True:
            now = time.monotonic()
            if now - status_at >= STATUS_EVERY:
                status_at = now
                self.send_status()
            if now - resend_at >= RESEND_EVERY:
                resend_at = now
                for text in list(self.pending.values()):
                    ws.send(text)
            for kind in list(self.paths):   # 순찰 코드가 맡긴 경로를 보낸다
                ws.send(self.paths.pop(kind))
            try:
                m = json.loads(ws.recv(timeout=0.2))   # 0.2초마다 돌아서 맡긴 경로가 늦어도 0.2초 안에 나간다
            except TimeoutError:
                continue
            if m.get('type') in COMMANDS:
                self.put(m)
            elif m.get('type') == 'ack':          # 서버가 이벤트를 저장함
                self.pending.pop(m.get('request_id'), None)
                if m.get('data') != {'result': 'ok'}:
                    print('서버가 이벤트 거절:', m.get('data'))
            elif m.get('code') == 'robot_message_invalid':   # 서버가 모르는 메시지라고 함 (서버가 아직 경로를 못 받으면 경로마다 옴) → 이벤트는 안 버린다
                if not told:
                    print('서버가 모르는 메시지라고 함 (경로 메시지면 서버가 아직 경로를 못 받는 것)')
                    told = True
            elif 'status' in m and 'code' in m:   # 서버 에러: jubjub처럼 기다리던 이벤트는 버린다
                print('서버 에러:', m['code'])
                self.pending.clear()
            else:
                print('모르는 서버 메시지:', m.get('type'))

    def put(self, m):   # 명령 모양이 맞으면 jubjub_manager로 넘긴다
        if isinstance(m.get('message_id'), str) and isinstance(m.get('data'), dict):
            self.commands.put(m)
        else:
            print('이상한 명령 무시:', m)

    def send(self, text):   # 연결돼 있으면 보낸다. 보냈으면 True
        try:
            self.ws.send(text)
            return True
        except Exception:   # 연결이 없거나(None) 끊김
            return False

    def send_status(self):   # 서버는 status에 ACK 안 함
        data = self.status()
        if data is not None:
            self.send(json.dumps(message('status', data)))

    def path(self, kind, patrol_id, points):   # 경로를 맡긴다: patrol_route(갈 경로)나 patrol_trail(지나온 경로). 보내기는 listen이 (ACK 없음)
        data = {'patrol_id': patrol_id, 'points': [{'x': x, 'y': y} for x, y in points]}
        self.paths[kind] = json.dumps(message(kind, data))

    def ack(self, command, ok, reason=None):   # 명령에 답. 보냈으면 True
        data = {'result': 'accepted' if ok else 'rejected'}
        if reason:
            data['reason'] = reason
        return self.send(json.dumps(message('ack', data, request_id=command['message_id'])))

    def event(self, kind, data):   # 서버 ACK가 올 때까지 다시 보낸다
        msg = message(kind, data)
        text = json.dumps(msg)
        self.pending[msg['message_id']] = text
        self.send(text)
