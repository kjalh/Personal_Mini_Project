/* global __dirname */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
function loadApi(baseUrl, fetch) {
  const cache = {};
  function load(file) {
    if (cache[file]) return cache[file];
    const output = (cache[file] = {});
    vm.runInNewContext(
      ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS },
      }).outputText,
      {
        exports: output,
        process: { env: { EXPO_PUBLIC_API_URL: baseUrl } },
        fetch,
        URLSearchParams,
        setTimeout,
        structuredClone,
        require: (name) => load(path.resolve(path.dirname(file), name + '.ts')),
      },
    );
    return output;
  }
  return {
    api: load(path.resolve(__dirname, '../src/api/decisions.ts')),
    client: load(path.resolve(__dirname, '../src/api/client.ts')),
  };
}
const list = [
  {
    id: '12',
    type: 'proposal',
    startedAt: '2026-12-08T01:00:00Z',
    time: '10:00',
    status: 'running',
    title: 'Checking route',
    details: [],
  },
];
const detail = {
  ...list[0],
  steps: [
    {
      seq: 0,
      stepType: 'query',
      title: 'Check point',
      reason: 'Repeated blockages',
      tool: 'get_point_detail',
      input: { point_id: 15 },
      output: { skipped: 3 },
      createdAt: '2026-12-08T01:00:01Z',
    },
  ],
};
test('list and detail call actual authenticated server and retain all step fields', async () => {
  const calls = [];
  const { api, client } = loadApi('https://example.com', async (url, options) => {
    calls.push({ url, options });
    return { ok: true, status: 200, json: async () => (url.includes('/logs/12') ? detail : list) };
  });
  client.setAuthToken('user-session');
  assert.equal(client.mockFor('decisions'), false);
  assert.deepEqual(await api.getDecisions({ type: 'proposal', limit: 3 }), list);
  assert.equal(calls[0].url, 'https://example.com/logs?type=proposal&limit=3');
  assert.equal(calls[0].options.headers.Authorization, 'Bearer user-session');
  assert.deepEqual(await api.getDecision('12'), detail);
  assert.equal(calls[1].url, 'https://example.com/logs/12');
});
test('missing server URL fails instead of returning fake decisions', async () => {
  const { api } = loadApi('', () => {
    throw new Error('must not fetch relative URL');
  });
  await assert.rejects(api.getDecisions(), { code: 'live_api_required' });
  await assert.rejects(api.getDecision('12'), { code: 'live_api_required' });
});
test('empty server records stay empty and errors propagate', async () => {
  let status = 200;
  const { api } = loadApi('https://example.com', async () => ({
    ok: status === 200,
    status,
    json: async () => (status === 200 ? [] : { code: 'log_not_found', message: 'Missing log' }),
  }));
  assert.deepEqual(await api.getDecisions(), []);
  status = 404;
  await assert.rejects(api.getDecision('12'), { code: 'log_not_found', status: 404 });
});

test('detail renders actual step reasons, tools, inputs and results without photo mock fields', () => {
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const output = {};
  const source = fs.readFileSync(path.resolve(__dirname, '../src/screens/logs/DecisionSteps.tsx'), 'utf8');
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText,
    {
      exports: output,
      require: (name) => {
        if (name === 'react/jsx-runtime') return require(name);
        if (name === 'react-native') return { View: 'section', StyleSheet: { create: (value) => value } };
        if (name === '@/components') return { Text: ({ children }) => React.createElement('span', null, children) };
        if (name === '@/theme') return { colors: {}, radius: {}, space: {} };
        throw new Error('Unexpected dependency: ' + name);
      },
    },
  );
  const html = renderToStaticMarkup(React.createElement(output.DecisionSteps, { steps: detail.steps }));
  for (const expected of ['Check point', 'Repeated blockages', 'get_point_detail', 'point_id', '15', 'skipped', '3']) {
    assert.ok(html.includes(expected), expected);
  }
  assert.ok(!html.includes('undefined'));
});
