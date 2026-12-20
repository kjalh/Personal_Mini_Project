/* global __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const ts = require('typescript');
const out = { exports: {} };
vm.runInNewContext(
  ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/screens/map/mapViewport.ts'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText,
  out,
);
const { moveViewport } = out.exports;
test('dragging follows the finger, including at the original scale', () => {
  const next = moveViewport(
    { scale: 1, x: 0, y: 0 },
    { x: 100, y: 100, distance: 0 },
    { x: 130, y: 80, distance: 0 },
    { width: 400, height: 400 },
  );
  assert.equal(next.x, 30);
  assert.equal(next.y, -20);
});
test('pinching keeps the map point under the moving midpoint and caps zoom', () => {
  const next = moveViewport(
    { scale: 1, x: 0, y: 0 },
    { x: 250, y: 200, distance: 100 },
    { x: 270, y: 200, distance: 200 },
    { width: 400, height: 400 },
  );
  assert.equal(next.scale, 2);
  assert.equal(next.x, -30);
  assert.equal(next.y, 0);
  assert.equal(
    moveViewport(
      next,
      { x: 200, y: 200, distance: 10 },
      { x: 200, y: 200, distance: 1000 },
      { width: 400, height: 400 },
    ).scale,
    3,
  );
});
