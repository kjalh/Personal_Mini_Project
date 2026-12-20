/* global __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const ts = require('typescript');

function compile(file, context) {
  const output = ts.transpileModule(fs.readFileSync(path.join(__dirname, file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, esModuleInterop: true },
  });
  const exports = {};
  vm.runInNewContext(output.outputText, { exports, ...context });
  return exports;
}
class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}
const park = { id: '11', catalogId: '2324', status: 'approved' };
const robot = { id: '7', parkId: '11', slamX: 0, slamY: -2, status: 'idle' };
function harness(request, mock = false) {
  const timers = new Map();
  let key = 0;
  const api = compile('../src/api/classroomDemo.ts', {
    AbortController,
    Error,
    setTimeout(fn, ms) {
      const id = ++key;
      timers.set(id, { fn, ms });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    require(name) {
      return name.includes('config')
        ? { classroomDemo: { enabled: true, catalogIds: ['2324'], pollMs: 500 } }
        : { ApiError, mockFor: () => mock, request };
    },
  });
  return {
    api,
    timers,
    tick(ms) {
      const entry = [...timers.entries()].find(([, t]) => t.ms === ms);
      assert.ok(entry);
      timers.delete(entry[0]);
      entry[1].fn();
    },
  };
}
async function flush() {
  for (let i = 0; i < 20; i++) await Promise.resolve();
}

test('승인된 시연 공원만 전환하고 기존 GET API만 사용한다', async () => {
  const calls = [];
  const run = harness(async (url, init) => {
    calls.push([url, init?.method ?? 'GET']);
    return url === '/park'
      ? park
      : url === '/robots'
        ? [robot, { ...robot, id: 'foreign', parkId: '12' }]
        : { catalogId: '2324', robotId: '7', station: null, points: [] };
  });
  assert.equal((await run.api.getClassroomPark()).catalogId, '2324');
  assert.equal(run.api.isClassroomDemoPark({ ...park, catalogId: '1' }), false);
  assert.equal(run.api.isClassroomDemoPark({ ...park, status: 'pending' }), false);
  assert.equal((await run.api.getClassroomRobots(park))[0].slamX, 0);
  assert.equal((await run.api.getClassroomRobots(park)).length, 1);
  await run.api.getClassroomRoute(park, '7');
  assert.ok(calls.every(([url, method]) => method === 'GET' && ['/park', '/robots', '/route?robotId=7'].includes(url)));
});

test('실제 서버가 없으면 목업 로봇을 실제 위치로 표시하지 않는다', async () => {
  const run = harness(() => {
    throw new Error('Must not request');
  }, true);
  assert.equal(await run.api.getClassroomPark(), null);
  await assert.rejects(() => run.api.getClassroomRobots(park));
});

test('기존 API의 공원·로봇 식별자가 달라지면 경로를 거부한다', async () => {
  for (const route of [
    { catalogId: '99', robotId: '7' },
    { catalogId: '2324', robotId: '8' },
  ]) {
    const run = harness(async () => route);
    await assert.rejects(() => run.api.getClassroomRoute(park, '7'));
  }
});

test('로봇 조회는 겹치지 않고 화면 종료 후 응답과 타이머를 정리한다', async () => {
  let resolve,
    requests = 0;
  const run = harness(
    () =>
      new Promise((done) => {
        resolve = done;
        requests++;
      }),
  );
  const snapshots = [];
  const stop = run.api.pollClassroomRobots(
    park,
    (rows) => snapshots.push(rows),
    () => {},
  );
  await flush();
  assert.equal(requests, 1);
  assert.ok(![...run.timers.values()].some((t) => t.ms === 500));
  resolve([robot]);
  await flush();
  assert.equal(snapshots.length, 1);
  run.tick(500);
  await flush();
  assert.equal(requests, 2);
  stop();
  resolve([robot]);
  await flush();
  assert.equal(snapshots.length, 1);
  assert.equal(run.timers.size, 0);
});

test('로봇이 아직 수신되지 않은 최초 화면에서도 경로 훅이 안전하게 열린다', () => {
  const hooks = compile('../src/hooks/useClassroomDemo.ts', {
    require(name) {
      if (name === 'react')
        return {
          useState: (initial) => [typeof initial === 'function' ? initial() : initial, () => {}],
          useEffect: () => {},
          useRef: (initial) => ({ current: initial }),
          useCallback: (callback) => callback,
        };
      if (name === '@react-navigation/native') return { useIsFocused: () => true };
      if (name === 'react-native') return { AppState: { currentState: 'active' } };
      return { ApiError };
    },
  });
  assert.equal(hooks.useClassroomRoute(park, undefined).route, undefined);
});
