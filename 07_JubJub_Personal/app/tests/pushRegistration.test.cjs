/* global __dirname */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const exportsPush = {};
vm.runInNewContext(
  ts.transpileModule(fs.readFileSync(__dirname + '/../src/utils/pushRegistration.ts', 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText,
  { exports: exportsPush },
);
test('push requires a device build, project and permission, channel precedes permission', async () => {
  const calls = [];
  const deps = {
    supported: true,
    projectId: 'project',
    prepareChannel: async () => calls.push('channel'),
    permission: async () => {
      calls.push('permission');
      return true;
    },
    token: async () => 'token',
    active: () => true,
    save: async () => calls.push('saved'),
  };
  await exportsPush.registerDevicePush({ ...deps, supported: false });
  assert.deepEqual(calls, []);
  await exportsPush.registerDevicePush({ ...deps, permission: async () => false });
  assert.deepEqual(calls, ['channel']);
  calls.length = 0;
  await exportsPush.registerDevicePush(deps);
  assert.deepEqual(calls, ['channel', 'permission', 'saved']);
});
test('logout during permission or token fetch prevents registration', async () => {
  let active = true,
    saved = false;
  await exportsPush.registerDevicePush({
    supported: true,
    projectId: 'project',
    prepareChannel: async () => {},
    permission: async () => true,
    token: async () => {
      active = false;
      return 'token';
    },
    active: () => active,
    save: async () => {
      saved = true;
    },
  });
  assert.equal(saved, false);
});

test('native token event during registration does not restart or cancel registration', async () => {
  let attempts = 0;
  let saved = 0;
  let refresh;
  refresh = exportsPush.createPushRefresh(
    () => 'session',
    async () => {
      attempts++;
      if (attempts < 3) void refresh(); // Android getDevicePushTokenAsync emits onNewToken.
      await Promise.resolve();
      saved++;
    },
    () => assert.fail('unexpected error'),
  );
  await refresh();
  assert.equal(attempts, 1);
  assert.equal(saved, 1);
});

test('a changed login session is processed after the in-flight registration finishes', async () => {
  let session = 'old';
  const calls = [];
  const refresh = exportsPush.createPushRefresh(
    () => session,
    async () => {
      calls.push(session);
      if (session === 'old') session = 'new';
    },
    () => assert.fail('unexpected error'),
  );
  await refresh();
  assert.deepEqual(calls, ['old', 'new']);
});

test('a failed registration releases the lock for a later retry', async () => {
  let attempts = 0;
  let errors = 0;
  const refresh = exportsPush.createPushRefresh(
    () => 'session',
    async () => {
      if (++attempts === 1) throw new Error('temporary network failure');
    },
    () => {
      errors++;
    },
  );
  await refresh();
  await refresh();
  assert.equal(attempts, 2);
  assert.equal(errors, 1);
});
