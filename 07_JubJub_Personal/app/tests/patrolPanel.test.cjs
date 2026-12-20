/* global __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/screens/map/patrolPanelSizing.ts'), 'utf8');
const out = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, out);
const { panelSizes, dragHeight, snapHeight } = out.exports;

test('patrol list leaves room for the map even on short screens', () => {
  for (const available of [300, 500, 800]) {
    const sizes = panelSizes(available);
    assert.ok(sizes.min <= sizes.initial && sizes.initial <= sizes.max);
    assert.ok(available - sizes.max >= 120);
  }
});
test('dragging the list down shrinks it and dragging up expands it within bounds', () => {
  const sizes = panelSizes(600);
  assert.equal(dragHeight(sizes.initial, 10000, sizes), sizes.min);
  assert.equal(dragHeight(sizes.initial, -10000, sizes), sizes.max);
  assert.equal(dragHeight(260, 40, sizes), 220);
});
test('release snaps to the closest height and a fast swipe follows its direction', () => {
  const sizes = panelSizes(600);
  assert.equal(snapHeight(sizes.min + 4, 0, sizes), sizes.min);
  assert.equal(snapHeight(sizes.max - 4, 0, sizes), sizes.max);
  assert.equal(snapHeight(sizes.initial, 1, sizes), sizes.min);
  assert.equal(snapHeight(sizes.initial, -1, sizes), sizes.max);
});
