/* global __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const ts = require('typescript');
function load(file, dependency = () => ({})) {
  const exports = {};
  const source = fs.readFileSync(path.join(__dirname, file), 'utf8');
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, {
    exports,
    require: dependency,
  });
  return exports;
}
const geo = load('../src/utils/geo.ts');
test('web clicks derive local coordinates from client position and map rectangle', () => {
  const api = load('../src/utils/classroomCoordinates.ts', () => geo);
  const target = { getBoundingClientRect: () => ({ left: 100, top: 200, width: 600, height: 274 }) };
  const point = api.mapPressPoint({ clientX: 400, clientY: 337 }, target, { width: 1200, height: 548 });
  assert.equal(point.x, 600);
  assert.equal(point.y, 274);
  assert.equal(api.mapPressPoint({}, target, { width: 1200, height: 548 }), null);
  const native = api.mapPressPoint({ locationX: 0, locationY: 12 }, 42, { width: 300, height: 400 });
  assert.equal(native.x, 0);
  assert.equal(native.y, 12);
});
const bounds = { southWest: { latitude: -1.89, longitude: -1.19 }, northEast: { latitude: 9.06, longitude: 8.56 } };
test('full-canvas center and origin follow the specification through existing bounds functions', () => {
  const center = geo.fromBoundsRatio(bounds, 0.5, 0.5);
  assert.ok(Math.abs(center.longitude - 3.685) < 1e-9);
  assert.ok(Math.abs(center.latitude - 3.585) < 1e-9);
  const zero = geo.toBoundsRatio(bounds, { latitude: 0, longitude: 0 });
  const result = geo.fromBoundsRatio(bounds, zero.fx, zero.fy);
  assert.ok(Math.abs(result.latitude) < 1e-9 && Math.abs(result.longitude) < 1e-9);
});
test('taps exclude letterboxing and roundtrip through geographic coordinates', () => {
  const api = load('../src/utils/classroomCoordinates.ts', () => geo);
  const map = { width: 975, height: 1095 };
  const viewport = { width: 1200, height: 547.5 };
  const left = (1200 - 487.5) / 2;
  const p = api.canvasPointToGeo(bounds, map, viewport, { x: left + 243.75, y: 273.75 });
  assert.ok(Math.abs(p.longitude - 3.685) < 1e-9);
  assert.ok(Math.abs(p.latitude - 3.585) < 1e-9);
  assert.equal(api.canvasPointToGeo(bounds, map, viewport, { x: 0, y: 100 }), null);
  const pixel = api.geoToCanvas(bounds, map, p);
  assert.equal(pixel.x, 487.5);
  assert.equal(pixel.y, 547.5);
});
test('wall exterior is rejected while the room interior remains editable', () => {
  const area = {
    outer: [
      { latitude: -0.71, longitude: -0.63 },
      { latitude: -0.71, longitude: 7.46 },
      { latitude: 7.95, longitude: 7.46 },
      { latitude: 7.95, longitude: -0.63 },
    ],
    holes: [],
  };
  assert.equal(geo.isInPark(bounds, area, { latitude: 0, longitude: 0 }), true);
  assert.equal(geo.isInPark(bounds, area, { latitude: -1, longitude: 0 }), false);
});
