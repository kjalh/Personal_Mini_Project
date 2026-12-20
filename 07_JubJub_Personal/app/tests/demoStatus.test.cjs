/* global __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const ts = require('typescript');
const exportsForTest = {};
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/screens/demo/demoStatus.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, { exports: exportsForTest });
const { frameIsFresh, taskCollections } = exportsForTest;
const taskExports = {};
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/screens/demo/demoTask.web.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, { exports: taskExports });
const { selectDemoTask } = taskExports;

test('only fresh robot reports for this task can confirm a physical unload', () => {
  const { sortMetric } = exportsForTest;
  const report = { phase: 'sort_verified', phase_detail: '순찰 #634 · 왼쪽 1개 · 오른쪽 1개 배출 확인' };
  assert.equal(sortMetric(report, '634', true).value, '배출 확인');
  assert.equal(sortMetric(report, '63', true).value, '완료 미확인');
  assert.equal(sortMetric(report, '634', false).value, '완료 미확인');
  assert.equal(sortMetric(report, null, true).value, '완료 미확인');
  assert.equal(sortMetric({ ...report, phase: 'idle' }, '634', true).value, '완료 미확인');
  assert.equal(sortMetric({ ...report, phase: 'sort_partial' }, '634', true).value, '일부 확인 필요');
});

test('old frames and future clock errors are never presented as live telemetry', () => {
  const now = 1_000_000;
  assert.equal(frameIsFresh(null, now), false);
  assert.equal(frameIsFresh({ stamp: { sec: 990, nanosec: 0 } }, now), true);
  assert.equal(frameIsFresh({ stamp: { sec: 989, nanosec: 999999999 } }, now), false);
  assert.equal(frameIsFresh({ stamp: { sec: 1031, nanosec: 0 } }, now), false);
  assert.equal(frameIsFresh({ occurred_at: 'bad timestamp', stamp: { sec: 1000, nanosec: 0 } }, now), false);
});

test('counts follow actual left/right routing, isolate the current task, and exclude failures', () => {
  const entries = [
    { taskId: '10', material: 'general', pickupResult: 'collected' },
    { taskId: '10', material: 'glass', pickupResult: 'collected' },
    { taskId: '10', material: 'can', pickupResult: 'collected' },
    { taskId: '10', material: 'plastic', pickupResult: 'collected' },
    { taskId: '10', material: 'plastic', pickupResult: 'failed' },
    { taskId: '10', material: 'general', pickupResult: null },
    { taskId: '9', material: 'general', pickupResult: 'collected' },
  ];
  const result = taskCollections(entries, '10');
  assert.equal(result.left, 2);
  assert.equal(result.right, 2);
  assert.equal(result.total, 4);
  assert.equal(taskCollections(entries, null), null);
  assert.equal('unloaded' in result, false);
});

test('finishing a patrol retains its pickup records and does not select a missed schedule', () => {
  const tasks = [
    { id: '12', taskType: 'patrol', result: 'missed' },
    { id: '11', taskType: 'station_move', result: 'completed' },
    { id: '10', taskType: 'patrol', result: 'completed' },
  ];
  const entries = [{ taskId: '10', material: 'general', pickupResult: 'collected' }];
  const during = selectDemoTask('10', tasks);
  const after = selectDemoTask(null, tasks);
  assert.equal(during.current, true);
  assert.equal(after.current, false);
  assert.equal(during.id, after.id);
  assert.equal(taskCollections(entries, during.id).right, taskCollections(entries, after.id).right);
  assert.equal(selectDemoTask(null, tasks.slice(0, 2)), null);
  assert.equal(selectDemoTask(null, []), null);
  assert.equal(selectDemoTask('13', tasks).id, '13');
});
