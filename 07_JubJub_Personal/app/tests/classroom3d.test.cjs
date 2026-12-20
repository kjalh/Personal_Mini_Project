const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const output = {};
vm.runInNewContext(
  ts.transpileModule(fs.readFileSync(__dirname + '/../src/utils/classroom3d.ts', 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText,
  { exports: output },
);
const bounds = { southWest: { latitude: 0, longitude: 0 }, northEast: { latitude: 10.95, longitude: 9.75 } };
test('converts geographic origin and edges into the preview SLAM axes', () => {
  const data = output.classroom3dPayload({
    bounds,
    robots: [{ id: '7', lat: 1.89, lng: 1.19, status: 'working', lastSeenAt: '2026-12-09T00:00:00Z', slamYaw: 0 }],
    selectedRobotId: '7',
    now: Date.parse('2026-12-09T00:00:01Z'),
    planned: [{ latitude: 10.95, longitude: 9.75 }],
  });
  assert.ok(Math.abs(data.robot.x) < 1e-9);
  assert.ok(Math.abs(data.robot.y) < 1e-9);
  assert.equal(data.robot.fresh, true);
  assert.ok(Math.abs(data.plan[0].x - 8.56) < 1e-9);
  assert.ok(Math.abs(data.plan[0].y - 9.06) < 1e-9);
});
test('missing, out-of-bounds and unselected positions never invent a robot', () => {
  for (const robot of [
    { id: '7', lat: null, lng: null },
    { id: '7', lat: 20, lng: 0 },
    { id: '8', lat: 1, lng: 1 },
  ]) {
    const data = output.classroom3dPayload({
      bounds,
      robots: [robot],
      selectedRobotId: '7',
      now: 0,
      planned: [{ latitude: NaN, longitude: 0 }],
    });
    assert.equal(data.robot, null);
    assert.equal(data.plan.length, 0);
  }
});
test('stale robot remains visible but marked as stale', () => {
  const data = output.classroom3dPayload({
    bounds,
    robots: [{ id: '7', lat: 1, lng: 1, status: 'offline' }],
    selectedRobotId: '7',
    now: 100,
  });
  assert.equal(data.robot.fresh, false);
});

test('bundled preview scripts parse without external module loading', () => {
  const { html } = require('../src/generated/classroom3dDocument.json');
  assert.ok(!html.includes('type="importmap"'));
  assert.ok(!html.includes('type="module"'));
  for (const [, script] of html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)) new vm.Script(script);
  assert.ok(html.includes('classroom-ready'));
});

test('live overlay updates robot and route geometry without reloading the scene', () => {
  const THREE = require('three');
  const scene = new THREE.Scene();
  const context = vm.createContext({ THREE, scene, window: {}, dirty: false });
  vm.runInContext(fs.readFileSync(__dirname + '/../src/screens/map/classroom3dOverlay.txt', 'utf8'), context);
  context.window.updateClassroomLive({
    type: 'classroom-live',
    robot: { x: 1, y: 2, yaw: 1, fresh: true },
    route: [
      { x: 0, y: 0 },
      { x: 1, y: 2 },
    ],
    plan: [],
  });
  assert.equal(scene.children.length, 1);
  const group = scene.children[0];
  assert.equal(group.children[1].position.x, 1);
  assert.equal(group.children[1].position.z, -2);
  let disposed = false;
  group.children[1].geometry.addEventListener('dispose', () => {
    disposed = true;
  });
  context.window.updateClassroomLive({
    type: 'classroom-live',
    robot: { x: 3, y: 4, yaw: 0, fresh: false },
    route: [],
    plan: [],
  });
  assert.equal(scene.children[0], group);
  assert.equal(group.children[0].position.x, 3);
  assert.equal(group.children[0].material.color.getHex(), 0x939baa);
  assert.equal(disposed, true);
  context.window.updateClassroomLive({ type: 'classroom-live', robot: null, route: [], plan: [] });
  assert.equal(group.children.length, 0);
});

test('3D route is solid green and the current plan is solid dark blue', () => {
  const THREE = require('three'),
    scene = new THREE.Scene();
  const context = vm.createContext({ THREE, scene, window: {}, dirty: false });
  vm.runInContext(fs.readFileSync(__dirname + '/../src/screens/map/classroom3dOverlay.txt', 'utf8'), context);
  const points = [
    { x: 0, y: 0 },
    { x: 1, y: 1 },
  ];
  context.window.updateClassroomLive({ type: 'classroom-live', route: points, plan: points, robot: null });
  const [route, plan] = scene.children[0].children;
  assert.equal(route.material.color.getHex(), 0x22c55e);
  assert.equal(plan.material.color.getHex(), 0x1d4ed8);
  assert.equal(route.material.isLineDashedMaterial, undefined);
  assert.equal(plan.material.isLineDashedMaterial, undefined);
  assert.ok(plan.renderOrder > route.renderOrder);
  assert.equal(plan.isMesh, true);
  assert.ok(plan.geometry.attributes.position.count >= 6);
});
