const assert = require('node:assert/strict');
const fs = require('node:fs');
const { test } = require('node:test');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const compile = (mod, filename) => {
  mod._compile(
    ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText,
    filename,
  );
};
require.extensions['.tsx'] = compile;
require.extensions['.ts'] = compile;
const keepout = require('../src/utils/keepout.ts');
const { KeepoutMap } = require('../src/components/KeepoutMap.tsx');

// room_04와 같은 지도 정보: 0.05m 칸, 원점 (-1.19, -1.89), 195×219칸
const MAP = { name: 'room_04', resolution: 0.05, origin: [-1.19, -1.89, 0], width: 195, height: 219 };
const zone = (id, source, status, rects, blockedCells = 0) => ({
  id,
  mapId: '1',
  source,
  status,
  rects,
  blockedCells,
  summary: null,
  runId: null,
  decidedAt: null,
  createdAt: '2026-12-11T05:00:00Z',
});

test('SLAM 사각형을 위쪽이 y가 큰 지도 그림 픽셀로 바꾼다', () => {
  const box = keepout.toPixels({ x0: -1.19, y0: 1.06, x1: 0.81, y1: 2.06 }, MAP);
  assert.ok(Math.abs(box.x) < 1e-9);
  assert.ok(Math.abs(box.width - 40) < 1e-9);
  assert.ok(Math.abs(box.height - 20) < 1e-9);
  // y1 = 2.06 → 위에서 219 - (2.06 + 1.89) / 0.05 = 140칸
  assert.ok(Math.abs(box.y - 140) < 1e-9);
});

test('막는 넓이를 m²로 바꾸고 자동 후보와 차이를 문장으로 쓴다', () => {
  assert.equal(keepout.blockedArea(11628, 0.05), 29.1);
  const auto = zone('1', 'auto', 'replaced', [], 11628);
  const agent = zone('2', 'agent', 'proposed', [], 11388);
  assert.equal(keepout.areaChange(agent, auto, 0.05), '자동 후보보다 0.6m² 덜 막아요');
  assert.equal(keepout.areaChange(auto, auto, 0.05), '');
  assert.equal(
    keepout.areaChange(zone('3', 'manual', 'applied', [], 11628), auto, 0.05),
    '자동 후보와 막는 넓이가 같아요',
  );
});

test('처음에는 확인 대기 → 적용 중 → 가장 최근 순으로 고른다', () => {
  const applied = zone('1', 'auto', 'applied', []);
  const agent = zone('3', 'agent', 'proposed', []);
  const auto = zone('2', 'auto', 'replaced', []);
  assert.equal(keepout.initialKeepout([agent, auto, applied]).id, '3');
  assert.equal(keepout.initialKeepout([auto, applied]).id, '1');
  assert.equal(keepout.initialKeepout([auto]).id, '2');
  assert.equal(keepout.initialKeepout([]), undefined);
  assert.equal(keepout.autoCandidates([agent, auto, applied]).id, '2');
});

test('검토 중·실패만 안내하고 끝난 검토는 안내하지 않는다', () => {
  const review = (status, summary = null) => ({ runId: '9', trigger: 'manual', status, summary, startedAt: '' });
  assert.equal(keepout.reviewNotice(null), null);
  assert.equal(keepout.reviewNotice(review('done', '통로를 열었어요')), null);
  assert.equal(keepout.reviewNotice(review('running')).tone, 'info');
  assert.deepEqual(keepout.reviewNotice(review('failed', 'LLM을 쓸 수 없어서 금지구역을 검토하지 못했어요')), {
    tone: 'warn',
    text: 'LLM을 쓸 수 없어서 금지구역을 검토하지 못했어요',
  });
  assert.equal(keepout.reviewNotice(review('failed')).text, '검토하지 못했어요. 자동 후보는 그대로 쓸 수 있어요.');
});

test('고른 금지구역은 칠하고 자동 후보는 번호를 붙여 점선으로 그린다', () => {
  const rect = { x0: 0, y0: 0, x1: 1, y1: 1 };
  const auto = zone('1', 'auto', 'replaced', [rect, rect, rect]);
  const agent = zone('2', 'agent', 'proposed', [rect, rect]);
  const html = renderToStaticMarkup(
    React.createElement(KeepoutMap, { map: MAP, imageUrl: 'blob:map', selected: agent, auto, showNumbers: true }),
  );
  assert.match(html, /<img src="blob:map" alt="room_04 지도"\/>/);
  assert.match(html, /viewBox="0 0 195 219"/);
  assert.equal(html.match(/class="ko-zone"/g).length, 2);
  assert.equal(html.match(/class="ko-candidate"/g).length, 3);
  assert.match(html, />3<\/text>/);

  const hidden = renderToStaticMarkup(
    React.createElement(KeepoutMap, { map: MAP, selected: agent, auto, showNumbers: false }),
  );
  assert.ok(!hidden.includes('ko-candidate'));
  assert.ok(!hidden.includes('<img'));
});
