// 로봇이 보낸 영어 사유·오류 설명을 화면 문구로 바꿔요. 서버 app/agent/daily_report.py와 같은 표예요.

/** 건너뛴 지점·줍기 실패 사유 코드 */
const REASON_TEXT: Record<string, string> = {
  navigation_failed: '길을 찾지 못함',
  blocked: '길이 막힘',
  path_blocked: '길이 막힘',
  grasp_failed: '집지 못함',
  unreachable: '닿지 않는 곳',
};

/** 로봇 오류 설명(detail)에 자주 오는 영어 문장 (소문자로 비교) */
const DETAIL_TEXT: Record<string, string> = {
  'navigation to home failed twice': '분리수거장 복귀 2번 실패',
  'patrol failed': '순찰 중 문제 발생',
};

const SENSOR_TEXT: Record<string, string> = { pose: '위치', lidar: '라이다', camera: '카메라', battery: '배터리' };
const HANGUL = /[가-힣]/;
const NO_DATA = /^no data:\s*(.*)$/i;
const BATTERY = /^battery_voltage\s*=\s*(\d+(?:\.\d+)?)$/i;

/** 사유: 한글은 그대로, 아는 코드는 한글로, 비어 있으면 '사유 없음', 모르는 영어는 '사유 미상' */
export function reasonText(value: string | null | undefined): string {
  const text = (value ?? '').trim();
  if (!text) return '사유 없음';
  if (REASON_TEXT[text]) return REASON_TEXT[text];
  return HANGUL.test(text) ? text : '사유 미상';
}

/** 오류 설명: 아는 모양만 한글로 바꾸고, 모르는 영어 문장은 보여 주지 않아요(null) */
export function detailText(value: string | null | undefined): string | null {
  const text = (value ?? '').trim();
  if (!text) return null;
  if (HANGUL.test(text)) return text;
  const known = DETAIL_TEXT[text.toLowerCase()];
  if (known) return known;
  const noData = NO_DATA.exec(text);
  if (noData) {
    const names = noData[1]
      .split(',')
      .map((name) => SENSOR_TEXT[name.trim().toLowerCase()])
      .filter(Boolean);
    return names.length ? `신호 없음: ${names.join('·')}` : '센서 신호 없음';
  }
  const battery = BATTERY.exec(text);
  if (battery) return `배터리 ${battery[1]}V`;
  return null;
}
