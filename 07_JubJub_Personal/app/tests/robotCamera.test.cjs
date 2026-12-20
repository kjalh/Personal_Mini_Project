/* global __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const ts = require('typescript');

function cameraHook() {
  let state;
  let effect;
  let cleanup;
  const requests = [];
  const output = {};
  vm.runInNewContext(
    ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/hooks/useRobotCamera.ts'), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS },
    }).outputText,
    {
      exports: output,
      URL,
      setTimeout,
      clearTimeout,
      require: (name) =>
        name === 'react'
          ? {
              useState: (initial) => {
                state ??= initial;
                return [
                  state,
                  (next) => {
                    state = next;
                  },
                ];
              },
              useEffect: (callback) => {
                effect = callback;
              },
            }
          : { getCameraUrl: (id) => new Promise((resolve, reject) => requests.push({ id, resolve, reject })) },
    },
  );
  return {
    requests,
    render: (id, attempt = 0) => output.useRobotCamera(id, attempt),
    run: () => {
      cleanup?.();
      cleanup = effect();
    },
    close: () => cleanup?.(),
  };
}

test('camera switches robots without exposing the previous URL or accepting late responses', async () => {
  const hook = cameraHook();
  hook.render('1');
  hook.run();
  hook.render('2');
  hook.run();
  hook.requests[0].resolve({ url: 'http://robot-one:8080/stream' });
  await Promise.resolve();
  assert.equal(hook.render('2').url, undefined);
  hook.requests[1].resolve({ url: 'http://robot-two:8080/stream' });
  await Promise.resolve();
  assert.equal(hook.render('2').url, 'http://robot-two:8080/stream');
  assert.equal(hook.render('1').url, undefined);
  hook.close();
});

test('camera reports disconnected robot and retries with a fresh URL', async () => {
  const hook = cameraHook();
  hook.render('1');
  hook.run();
  hook.requests[0].reject(new Error('로봇이 연결되어 있지 않아요'));
  await Promise.resolve();
  assert.equal(hook.render('1').error, '로봇이 연결되어 있지 않아요');
  assert.equal(hook.render('1', 1).error, undefined);
  hook.run();
  hook.requests[1].resolve({ url: 'http://robot-new:8080/stream' });
  await Promise.resolve();
  assert.equal(hook.render('1', 1).url, 'http://robot-new:8080/stream');
  hook.close();
});

test('camera rejects executable URLs and ignores responses after leaving the screen', async () => {
  const hook = cameraHook();
  hook.render('1');
  hook.run();
  hook.requests[0].resolve({ url: 'javascript:alert(1)' });
  await Promise.resolve();
  assert.ok(hook.render('1').error);
  hook.render('1', 1);
  hook.run();
  hook.close();
  hook.requests[1].resolve({ url: 'http://robot:8080/stream' });
  await Promise.resolve();
  assert.equal(hook.render('1', 1).url, undefined);
});
