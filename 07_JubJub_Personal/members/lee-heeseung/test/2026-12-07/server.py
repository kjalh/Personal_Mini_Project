# 서버 WebSocket 통신: hello, status(2초), 명령(patrol_start/stop), 이벤트 재전송(10초), 경로(patrol_route/trail).

import json
import queue
import threading
import time
import uuid
from datetime import datetime, timezone

from websockets.sync.client import connect

STATUS_EVERY = 2.0    # 상태 전송 간격(초)
RESEND_EVERY = 10.0   # 미응답 이벤트 재전송 간격(초)
COMMANDS = ('patrol_start', 'patrol_stop')


def message(kind, data, **extra):
    return {'type': kind, 'message_id': str(uuid.uuid4()), **extra,
            'occurred_at': datetime.now(timezone.utc).isoformat(), 'data': data}


class Server:

    def __init__(self, url, robot_id, token):
        self.url = url
        self.headers = {'X-Robot-Id': str(robot_id), 'Authorization': f'Bearer {token}'}
        self.commands = queue.Queue()   # 수신 명령 큐
        self.pending = {}               # ACK 대기 이벤트 {message_id: json_text}
        self.paths = {}                 # 전송 대기 경로 {kind: json_text} (밀리면 최신만 유지)
        self.ws = None
        self.status = None

    def start(self, status):
        self.status = status
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):   # 끊기면 3초 뒤 재연결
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

    def hello(self, ws):   # 연결 직후 상태 전송 후 ACK 대기 (도중 온 명령은 ACK 뒤 처리)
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
            else:
                raise RuntimeError(f'hello 답이 이상함: {m.get("code", m.get("type"))}')

    def listen(self, ws):   # 상태·재전송·경로 송신과 명령·ACK 수신을 함께 처리
        status_at = resend_at = 0.0
        told = False
        while True:
            now = time.monotonic()
            if now - status_at >= STATUS_EVERY:
                status_at = now
                data = self.status()
                if data is not None:
                    ws.send(json.dumps(message('status', data)))
            if now - resend_at >= RESEND_EVERY:
                resend_at = now
                for text in list(self.pending.values()):
                    ws.send(text)
            for kind in list(self.paths):
                text = self.paths.pop(kind, None)
                if text:
                    ws.send(text)
            try:
                m = json.loads(ws.recv(timeout=0.2))
            except TimeoutError:
                continue
            if m.get('type') in COMMANDS:
                self.put(m)
            elif m.get('type') == 'ack':
                self.pending.pop(m.get('request_id'), None)
                if m.get('data') != {'result': 'ok'}:
                    print('서버가 이벤트 거절:', m.get('data'))
            elif m.get('code') == 'robot_message_invalid':
                if not told:
                    print('서버가 모르는 메시지라고 함 (경로 메시지면 서버가 아직 경로를 못 받는 것)')
                    told = True
            elif 'status' in m and 'code' in m:
                print('서버 에러:', m['code'])
                self.pending.clear()
            else:
                print('모르는 서버 메시지:', m.get('type'))

    def put(self, m):
        if isinstance(m.get('message_id'), str) and isinstance(m.get('data'), dict):
            self.commands.put(m)
        else:
            print('이상한 명령 무시:', m)

    def send(self, text):
        try:
            self.ws.send(text)
            return True
        except Exception:
            return False

    def path(self, kind, patrol_id, points):
        data = {'patrol_id': patrol_id, 'points': [{'x': x, 'y': y} for x, y in points]}
        self.paths[kind] = json.dumps(message(kind, data))

    def ack(self, command, ok, reason=None):
        data = {'result': 'accepted' if ok else 'rejected'}
        if reason:
            data['reason'] = reason
        return self.send(json.dumps(message('ack', data, request_id=command['message_id'])))

    def event(self, kind, data):
        msg = message(kind, data)
        text = json.dumps(msg)
        self.pending[msg['message_id']] = text
        self.send(text)
