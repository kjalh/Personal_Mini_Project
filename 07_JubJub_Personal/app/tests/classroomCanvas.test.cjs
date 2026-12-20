/* global __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
function compile(file, requireModule) {
  const exports = {};
  const source = fs.readFileSync(path.join(__dirname, file), 'utf8');
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    }).outputText,
    { exports, require: requireModule, process: { env: {} } },
  );
  return exports;
}
const geo = compile('../src/utils/geo.ts', () => ({}));
const utils = compile('../src/utils/classroomCoordinates.ts', () => geo);
const registrationUtils = compile('../src/utils/classroomImageRegistration.ts', () => ({}));
const config = compile('../src/config/classroomDemo.ts', (name) => name).classroomDemo;
const bounds = { southWest: { latitude: -1.89, longitude: -1.19 }, northEast: { latitude: 9.06, longitude: 8.56 } };
function scene(props) {
  class Value {
    constructor(value) {
      this.value = value;
    }
  }
  const Animated = {
    Value,
    add: (v, d) => v.value + d,
    createAnimatedComponent: (type) => (p) =>
      React.createElement(
        type,
        Object.fromEntries(Object.entries(p).map(([k, v]) => [k, v instanceof Value ? v.value : v])),
      ),
  };
  const { ClassroomCanvas } = compile('../src/screens/map/ClassroomCanvas.tsx', (name) => {
    if (name === 'react' || name === 'react/jsx-runtime') return require(name);
    if (name === 'expo-image') return { Image: ({ source }) => React.createElement('img', { src: source }) };
    if (name === 'react-native')
      return {
        Animated,
        StyleSheet: { create: (v) => v, absoluteFill: {} },
        View: ({ children }) => React.createElement('div', null, children),
      };
    if (name === 'react-native-svg')
      return {
        __esModule: true,
        default: ({ accessibilityLabel, ...p }) =>
          React.createElement('svg', { 'aria-label': accessibilityLabel, ...p }),
        Circle: 'circle',
        G: 'g',
        Line: 'line',
        Polyline: 'polyline',
        Text: 'text',
        Image: 'image',
        Defs: 'defs',
        ClipPath: 'clipPath',
        Rect: 'rect',
      };
    if (name.includes('classroomCoordinates')) return utils;
    if (name.includes('classroomImageRegistration')) return registrationUtils;
    if (name.includes('utils/geo')) return geo;
    if (name.includes('config'))
      return {
        classroomDemo: {
          ...config,
          width: 975,
          height: 1095,
          startRatio: { fx: 1.19 / 9.75, fy: 9.06 / 10.95 },
          floorplanImage: 'classroom-original.png',
          animationMs: 450,
        },
      };
    return {
      colors: {
        brand: 'blue',
        brandText: 'navy',
        text: 'black',
        card: 'white',
        done: 'green',
        error: 'red',
        textDisabled: 'gray',
      },
    };
  });
  return renderToStaticMarkup(
    React.createElement(ClassroomCanvas, { bounds, robots: [], markers: [], now: Date.now(), ...props }),
  );
}
test('classroom plan image is displayed without obsolete controls', () => {
  const html = scene({});
  assert.ok(html.includes('classroom-original.png'));
  assert.ok(html.includes('viewBox="0 0 975 1095"'));
  assert.ok(!html.includes('<button'));
  assert.ok(!html.includes('map.png'));
  assert.ok(html.includes('position:absolute'));
  assert.ok(html.includes('z-index:1'));
  assert.equal((html.match(/<image /g) ?? []).length, 1);
  assert.equal((html.match(/<svg[ >]/g) ?? []).length, 1);
  assert.equal((html.match(/<clipPath /g) ?? []).length, 1);
});

test('plan image covers the full SLAM canvas 1:1, so its walls sit at their SLAM meters', () => {
  const r = config.imageRegistration;
  // 이미지 200 px/m, 화면 100 unit/m. 벽 안쪽 모서리 (-0.3, 7.73) · (6.67, -0.67) m
  const toImage = (x, y) => ({ x: (x + 1.19) * 200, y: (9.06 - y) * 200 });
  const toCanvas = (x, y) => ({ x: (x + 1.19) * 100, y: (9.06 - y) * 100 });
  for (const [x, y] of [
    [-0.3, 7.73],
    [6.67, -0.67],
    [0, 0],
  ]) {
    const p = registrationUtils.registeredImagePoint(r, toImage(x, y));
    const q = toCanvas(x, y);
    assert.ok(Math.abs(p.x - q.x) < 1e-8);
    assert.ok(Math.abs(p.y - q.y) < 1e-8);
  }
  const tiles = registrationUtils.registeredImageTiles(r);
  assert.equal(tiles.length, 1);
  assert.ok(Math.abs(tiles.reduce((area, tile) => area + tile.width * tile.height, 0) - 975 * 1095) < 1e-8);
});

test('SLAM origin is a separate marker at the map start even without a robot', () => {
  const html = scene({});
  // 분리수거장 이름과 겹쳐서 "시작점 (0, 0)" 글씨는 빼고 점만 그려요
  assert.ok(!html.includes('시작점 (0, 0)'));
  const group = html.match(/<g id="slam-start-point">([\s\S]*?)<\/g>/);
  assert.ok(group);
  const point = group[1].match(/<circle cx="([^"]+)" cy="([^"]+)"/);
  assert.ok(Math.abs(Number(point[1]) - 119) < 1e-8);
  assert.ok(Math.abs(Number(point[2]) - 906) < 1e-8);
});
test('route, robot and detection markers all use geographic bounds, without SLAM inputs', () => {
  const html = scene({
    selectedRobotId: '7',
    robots: [
      { id: '7', name: 'Live robot', status: 'idle', lat: 0, lng: 0, lastSeenAt: new Date().toISOString(), slamYaw: 0 },
    ],
    markers: [
      { id: 's', kind: 'station', name: 'Home', position: { latitude: 0, longitude: 0 } },
      { id: 'p', kind: 'point', name: 'Point', position: { latitude: 3.585, longitude: 3.685 } },
    ],
    detections: [{ id: 'd', position: { latitude: 1, longitude: 1 } }],
  });
  assert.ok(!html.includes('Live robot'));
  assert.ok(html.includes('id="robot-position-7"'));
  assert.ok(html.includes('Home'));
  assert.ok(html.includes('Point'));
  assert.ok(!html.includes('<polyline'));
  assert.ok(html.includes('fill="red"'));
  assert.ok(!html.includes('NaN'));
});
test('floorplan canvas and measured wall boundaries are preserved in the SVG asset', () => {
  const source = fs.readFileSync(path.join(__dirname, '../assets/classroom-demo/floorplan.svg'), 'utf8');
  assert.ok(source.includes('viewBox="0 0 975 1095"'));
  assert.ok(source.includes('x="56.0"'));
  assert.ok(source.includes('y="111.0"'));
  assert.ok(source.includes('width="809.0"'));
  assert.ok(source.includes('height="866.0"'));
});

test('indoor map handles taps, rejects wall exterior and leaves ordinary parks unchanged', () => {
  let pressed,
    added,
    outside,
    park = {
      catalogId: '2324',
      bounds,
      area: {
        outer: [
          { latitude: -0.71, longitude: -0.63 },
          { latitude: -0.71, longitude: 7.46 },
          { latitude: 7.95, longitude: 7.46 },
          { latitude: 7.95, longitude: -0.63 },
        ],
        holes: [],
      },
    };
  const { ClassroomParkMap } = compile('../src/components/ClassroomParkMap.tsx', (name) => {
    if (name === 'react') return { ...React, useState: () => [{ width: 1200, height: 547.5 }, () => {}] };
    if (name === 'react/jsx-runtime') return require(name);
    if (name === 'react-native')
      return {
        Pressable: (p) => {
          pressed = p;
          return React.createElement('div', null, p.children);
        },
        View: ({ children }) => React.createElement('div', null, children),
        StyleSheet: { absoluteFill: {} },
      };
    if (name.includes('useClassroomDemo')) return { useClassroomDemoPark: () => park };
    if (name.includes('ClassroomCanvas'))
      return { ClassroomCanvas: () => React.createElement('span', null, 'indoor-floorplan') };
    if (name.includes('classroomCoordinates')) return utils;
    if (name.includes('utils/geo')) return geo;
    if (name.includes('config')) return { classroomDemo: { width: 975, height: 1095 } };
    return { ParkMap: () => React.createElement('span', null, 'outdoor-map') };
  });
  const render = () =>
    renderToStaticMarkup(
      React.createElement(ClassroomParkMap, {
        bounds,
        catalogId: '2324',
        onLongPress: (p) => {
          added = p;
        },
        onLongPressOutside: (p) => {
          outside = p;
        },
      }),
    );
  assert.ok(render().includes('indoor-floorplan'));
  assert.equal(pressed.onLongPress, undefined);
  pressed.onPress({ nativeEvent: { locationX: 600, locationY: 273.75 } });
  assert.ok(Math.abs(added.longitude - 3.685) < 1e-9);
  added = undefined;
  pressed.onPress({
    nativeEvent: { clientX: 700, clientY: 473.75 },
    currentTarget: { getBoundingClientRect: () => ({ left: 100, top: 200, width: 1200, height: 547.5 }) },
  });
  assert.ok(added);
  assert.ok(Math.abs(added.longitude - 3.685) < 1e-9);
  pressed.onPress({ nativeEvent: { locationX: 600, locationY: 542 } });
  assert.ok(outside);
  park = null;
  assert.ok(render().includes('outdoor-map'));
});
test('canvas draws current plan and recorded trail as solid lines with a labeled stop', () => {
  const html = scene({
    planned: [
      { latitude: 0, longitude: 0 },
      { latitude: 3, longitude: 3 },
    ],
    walked: [
      { latitude: 0, longitude: 0 },
      { latitude: 1, longitude: 1.2 },
      { latitude: 2, longitude: 2 },
    ],
    stops: [{ id: 'e', position: { latitude: 2, longitude: 2 }, label: '14:11 길이 막혀 멈춤' }],
  });
  const lines = html.match(/<polyline [^>]*>/g) ?? [];
  assert.equal(lines.length, 2);
  assert.ok(!lines[0].includes('stroke-dasharray'));
  assert.ok(!lines[1].includes('stroke-dasharray'));
  assert.ok(html.includes('14:11 길이 막혀 멈춤'));
});
