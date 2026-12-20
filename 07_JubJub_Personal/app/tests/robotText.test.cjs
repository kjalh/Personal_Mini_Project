const assert = require('node:assert/strict');
const fs = require('node:fs');
const { test } = require('node:test');

const ts = require('typescript');

require.extensions['.ts'] = (mod, filename) => {
  const result = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  });
  mod._compile(result.outputText, filename);
};
const { reasonText, detailText } = require('../src/utils/robotText.ts');

test('로봇이 보낸 사유 코드는 한글로, 모르는 영어는 사유 미상으로 보여 준다', () => {
  assert.equal(reasonText('navigation_failed'), '길을 찾지 못함');
  assert.equal(reasonText('grasp_failed'), '집지 못함');
  assert.equal(reasonText('사람이 많아요'), '사람이 많아요');
  assert.equal(reasonText(null), '사유 없음');
  assert.equal(reasonText('something_new'), '사유 미상');
});

test('로봇 오류 설명은 아는 모양만 한글로 바꾸고 모르는 영어는 숨긴다', () => {
  assert.equal(detailText('No data: lidar, camera'), '신호 없음: 라이다·카메라');
  assert.equal(detailText('Navigation to home failed twice'), '분리수거장 복귀 2번 실패');
  assert.equal(detailText('battery_voltage=10.6'), '배터리 10.6V');
  assert.equal(detailText('나뭇가지'), '나뭇가지');
  assert.equal(detailText('Unexpected stack trace'), null);
  assert.equal(detailText(null), null);
});
