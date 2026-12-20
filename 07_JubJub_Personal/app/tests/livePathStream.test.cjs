const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const out = {};
const sockets = [];
let retry;
class Socket {
  constructor(url) {
    this.url = url;
    sockets.push(this);
  }
  send(value) {
    this.sent = JSON.parse(value);
  }
  close() {
    this.closed = true;
  }
}
vm.runInNewContext(
  ts.transpileModule(fs.readFileSync(__dirname + '/../src/utils/livePathStream.ts', 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText,
  {
    exports: out,
    WebSocket: Socket,
    setTimeout: (fn) => {
      retry = fn;
      return 1;
    },
    clearTimeout: () => {
      retry = undefined;
    },
  },
);
test('receives snapshots immediately, reconnects and closes cleanly', () => {
  const values = [];
  const stop = out.connectLivePath('https://example.com/api', '6', 'secret', (value) => values.push(value));
  assert.equal(sockets[0].url, 'wss://example.com/api/ws/robots/6/live-path');
  sockets[0].onopen();
  assert.equal(sockets[0].sent.token, 'secret');
  sockets[0].onmessage({ data: JSON.stringify({ taskId: '7', route: [{ x: 1 }], trail: [] }) });
  assert.equal(values[0].route[0].x, 1);
  sockets[0].onmessage({ data: 'invalid json' });
  sockets[0].onmessage({ data: JSON.stringify({ taskId: '7', route: [{ x: 3 }], trail: [] }) });
  assert.equal(values[1].route[0].x, 3);
  sockets[0].onclose({ code: 1006 });
  retry();
  assert.equal(sockets.length, 2);
  stop();
  assert.equal(sockets[1].closed, true);
  sockets[1].onmessage({ data: JSON.stringify({ taskId: null, route: [], trail: [] }) });
  assert.equal(values.length, 2);
});

test('authentication failures do not reconnect and tokens stay out of the URL', () => {
  for (const code of [4401, 4403]) {
    retry = undefined;
    const stop = out.connectLivePath('http://example.com', '1', 'private-token', () => {});
    const socket = sockets.at(-1);
    assert.ok(!socket.url.includes('private-token'));
    socket.onclose({ code });
    assert.equal(retry, undefined);
    stop();
  }
});
