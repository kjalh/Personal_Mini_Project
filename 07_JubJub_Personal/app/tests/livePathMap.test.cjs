/* global __dirname */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const point = (latitude, longitude) => ({ latitude, longitude });
const ahead = [point(1, 2), point(3, 4)];
const full = [point(98, 98), point(99, 99)];
const trail = [point(0, 0), point(0.2, 0.1)];
const failedDetection = {
  id: 'missed',
  pickupResult: 'failed',
  material: 'plastic',
  position: point(1, 1),
  detectedAt: '2026-12-08T00:00:00Z',
};
const saved = {
  points: [{ id: '1', name: 'A', position: point(99, 99) }],
  station: point(98, 98),
  robotId: '7',
  robotName: 'Jubbot',
  position: point(1, 1),
};
function renderMap(indoor, route, past = false, zoom = 1, fullRoute = full, camera = false) {
  const jsx = (type, props) => ({ type, props });
  const components = Object.fromEntries(
    ['Button', 'FilterBar', 'FilterChip', 'Header', 'Icon', 'ParkMap', 'Text'].map((name) => [name, name]),
  );
  const dependencies = {
    'react/jsx-runtime': { jsx, jsxs: jsx },
    react: {
      useState: (v) => [
        camera && v === 'live' ? 'camera' : past && v === 'live' ? 'past' : v === 1 ? zoom : v,
        () => {},
      ],
      useMemo: (fn) => fn(),
      useRef: () => ({}),
      useCallback: (fn) => fn,
    },
    'react-native': {
      View: 'View',
      Pressable: 'Pressable',
      ScrollView: 'ScrollView',
      StyleSheet: { create: (s) => s },
    },
    'react-native-safe-area-context': { SafeAreaView: 'SafeAreaView' },
    '@react-navigation/native': { useFocusEffect: () => {} },
    '@/components': components,
    '@/hooks/useClassroomDemo': {
      useClassroomDemoPark: () => null,
      useClassroomRobots: () => ({ robots: [{ id: '7', name: 'Jubbot', status: 'working' }] }),
      useClassroomRoute: () => ({ route: saved }),
      useClassroomDetections: () => ({ detections: [failedDetection] }),
    },
    '@/hooks/useDebugFrame': {
      useDebugFrame: (id, enabled) => ({ frame: enabled ? { robot_id: id } : null, connected: enabled }),
    },
    '@/hooks/useLivePaths': {
      useLivePaths: () => ({ 7: { route: fullRoute, plan: route, trail } }),
      livePathCoords: (p) => p ?? [],
    },
    '@/hooks/useMap': {
      useSavedRouteMap: () => ({
        data: { routes: [saved], stations: [], detections: [failedDetection], updatedAt: '2026-12-08T00:00:00Z' },
      }),
    },
    '@/hooks/usePatrols': { usePatrolPath: () => ({ data: { points: trail, errors: [], detections: [] } }) },
    '@/theme': {
      colors: { brand: 'blue', textSub: 'gray', patrolRoute: '#22c55e', navPlan: '#1d4ed8' },
      space: {},
      radius: {},
      layout: {},
    },
    '@/icons': { icons: {} },
    '@/config/classroomDemo': { classroomDemo: {} },
    '@/utils/classroomCoordinates': { referenceTargets: () => [], isRobotFresh: () => true },
    '@/utils/date': { formatTime: () => '' },
    '@/utils/route': { loopPath: () => [point(98, 98), point(99, 99)] },
  };
  const output = {};
  const file = indoor ? 'map/ClassroomMapScreen.tsx' : 'MapScreen.tsx';
  vm.runInNewContext(
    ts.transpileModule(fs.readFileSync(__dirname + '/../src/screens/' + file, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText,
    {
      exports: output,
      require: (name) => {
        if (dependencies[name]) return dependencies[name];
        if (name.endsWith('/usePastPatrol'))
          return { usePastPatrol: () => ({ patrols: [], selected: { id: '42', hasPath: true } }) };
        if (name.endsWith('/pastPatrol')) return { pathCoords: () => trail, patrolHeadline: () => '' };
        if (name === './Classroom3dCanvas') return { Classroom3dCanvas: 'Classroom3dCanvas' };
        if (name === './PastMapViewport') return { PastMapViewport: 'PastMapViewport' };
        if (name === './ClassroomCanvas') return { ClassroomCanvas: 'ClassroomCanvas' };
        if (name.endsWith('/RobotCameraPanel')) return { RobotCameraPanel: 'RobotCameraPanel' };
        return { MapRefreshArea: 'MapRefreshArea' };
      },
    },
  );
  let tree = indoor ? output.ClassroomMapScreen({ park: {} }) : output.MapScreen({ navigation: {} });
  if (!indoor) tree = tree.type(tree.props);
  const chips = [];
  function collect(node) {
    if (!node || typeof node !== 'object') return;
    if (node.type === 'FilterChip') chips.push(node.props.label);
    for (const child of [node.props?.children].flat(Infinity)) collect(child);
  }
  collect(tree);
  assert.deepEqual(chips.slice(0, 3), ['실시간', '지난 순찰', '모니터링']);
  function find(node) {
    if (!node || typeof node !== 'object') return;
    if (indoor && !past && node.type?.name === 'LiveMapArea') assert.equal(node.type(node.props).props.style.flex, 1);
    if (indoor && !past && Array.isArray(node.props?.style)) {
      const transform = node.props.style.find((s) => s?.transform)?.transform;
      if (transform) assert.equal(transform[0].scale, 1);
    }
    if (node.type === (indoor ? (past ? 'ClassroomCanvas' : 'Classroom3dCanvas') : 'ParkMap')) return node.props;
    if (camera && node.type === 'RobotCameraPanel') return node.props;
    for (const child of [node.props?.children].flat(Infinity)) {
      const found = find(child);
      if (found) return found;
    }
  }
  return find(tree);
}
for (const indoor of [true, false]) {
  test((indoor ? 'indoor' : 'outdoor') + ' camera tab receives assigned robots', () => {
    const panel = renderMap(indoor, ahead, false, 1, full, true);
    assert.equal(panel.robotName, 'Jubbot');
    assert.equal(panel.frame.robot_id, '7');
    assert.equal(panel.connected, true);
    assert.equal(panel.miniMap.type, indoor ? 'ClassroomCanvas' : 'ParkMap');
  });
  test(
    (indoor ? 'indoor' : 'outdoor') + ' live map shows both routes and an unnamed robot position, without trail',
    () => {
      const map = renderMap(indoor, ahead);
      if (indoor) {
        assert.deepEqual(map.planned, ahead);
        assert.deepEqual(map.patrolRoute, full);
        assert.equal(map.walked, undefined);
        assert.equal(map.robots[0].id, '7');
      } else {
        assert.deepEqual(map.routes[0].coords, full);
        assert.deepEqual(map.routes[1].coords, ahead);
        assert.equal(map.routes[0].color, '#22c55e');
        assert.equal(map.routes[1].color, '#1d4ed8');
        assert.equal(map.routes[0].solid, true);
        assert.equal(map.routes[1].solid, true);
        assert.equal(map.routes[1].width, 5);
        assert.equal(map.routes.length, 2);
        const robot = map.markers.find((marker) => marker.kind === 'robot');
        assert.ok(robot);
        assert.equal(robot.label, undefined);
        assert.equal(robot.showLabel, false);
      }
      const empty = renderMap(indoor, []);
      if (indoor) assert.equal(empty.planned.length, 0);
      else {
        assert.equal(empty.routes.length, 1);
        assert.deepEqual(empty.routes[0].coords, full);
      }
    },
  );
  test((indoor ? 'indoor' : 'outdoor') + ' past patrol still shows recorded trail', () => {
    const map = renderMap(indoor, ahead, true);
    if (indoor) {
      assert.deepEqual(map.walked, trail);
      assert.equal(map.planned, undefined);
      assert.equal(map.patrolRoute, undefined);
    } else {
      assert.deepEqual(map.routes[0].coords, trail);
      assert.equal(map.routes[0].solid, true);
    }
  });
}

test('switching from zoomed past patrol keeps the live 3D viewport full size', () => {
  const map = renderMap(true, ahead, false, 3);
  assert.equal(map.robots[0].id, '7');
});

for (const indoor of [true, false])
  test((indoor ? 'indoor' : 'outdoor') + ' does not connect saved patrol points when robot route is absent', () => {
    const map = renderMap(indoor, [], false, 1, []);
    if (indoor) assert.equal(map.patrolRoute.length, 0);
    else assert.equal(map.routes.length, 0);
  });

for (const indoor of [true, false]) {
  test((indoor ? 'indoor' : 'outdoor') + ' live map hides failed pickup markers while keeping the robot', () => {
    const map = renderMap(indoor, ahead);
    if (indoor) {
      assert.equal(map.detections.length, 0);
      assert.equal(map.robots.length, 1);
    } else {
      assert.ok(map.markers.every((marker) => marker.kind !== 'unpickable'));
      assert.ok(map.markers.some((marker) => marker.kind === 'robot'));
    }
  });
}
