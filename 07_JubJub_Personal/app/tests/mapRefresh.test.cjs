/* global __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/screens/map/mapRefreshGesture.ts'), 'utf8');
const out = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, out);
test('map refresh accepts a deliberate single-finger downward pull', () => {
  assert.equal(out.exports.captureMapPull({ dx: 3, dy: 30, numberActiveTouches: 1 }), true);
  assert.equal(out.exports.captureMapPull({ dx: 30, dy: 20, numberActiveTouches: 1 }), false);
  assert.equal(out.exports.captureMapPull({ dx: 0, dy: -30, numberActiveTouches: 1 }), false);
  assert.equal(out.exports.captureMapPull({ dx: 0, dy: 30, numberActiveTouches: 2 }), false);
  assert.equal(out.exports.captureMapPull({ dx: 0, dy: 8, numberActiveTouches: 1 }), false);
});
test('refresh triggers only after passing the release threshold', () => {
  assert.equal(out.exports.releasedMapPull(71), false);
  assert.equal(out.exports.releasedMapPull(72), true);
  assert.equal(out.exports.releasedMapPull(120), true);
});

test('adding a second finger cancels refresh until all fingers are lifted', () => {
  const sequence = { active: false, multiTouch: false };
  out.exports.trackMapPull(sequence, 1);
  out.exports.trackMapPull(sequence, 2);
  out.exports.trackMapPull(sequence, 1);
  assert.equal(out.exports.captureMapPull({ dx: 0, dy: 100, numberActiveTouches: 1 }, sequence), false);
  assert.equal(out.exports.releasedMapPull(100, sequence), false);
  out.exports.trackMapPull(sequence, 0);
  out.exports.trackMapPull(sequence, 1);
  assert.equal(out.exports.releasedMapPull(100, sequence), true);
});
