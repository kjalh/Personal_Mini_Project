// A-02 지도 - 지난 순찰: 목록 · 지도에 쓰는 글자와 좌표 계산
import type { LatLng, PatrolPath, PatrolResult, PatrolSummary } from '@/api/types';
import type { Tone } from '@/theme';
import { formatTime } from '@/utils/date';

const DAYS = ['일', '월', '화', '수', '목', '금', '토'];
export const DAY_MS = 86400000;

/** 그날 0시 */
export function startOfDay(d: Date) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

export function addDays(d: Date, n: number) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
}

/** 12월 4일 (오늘) · 12월 3일 (어제) · 12월 1일 (화) */
export function dateLabel(date: Date, today: Date) {
  const gap = Math.round((startOfDay(today).getTime() - startOfDay(date).getTime()) / DAY_MS);
  const tail = gap === 0 ? '오늘' : gap === 1 ? '어제' : DAYS[date.getDay()];
  return `${date.getMonth() + 1}월 ${date.getDate()}일 (${tail})`;
}

export const RESULT_BADGE: Record<PatrolResult, { label: string; tone: Tone }> = {
  completed: { label: '완료', tone: 'done' },
  stopped: { label: '멈춤', tone: 'warn' },
  aborted: { label: '중단', tone: 'error' },
  missed: { label: '못 함', tone: 'neutral' },
  running: { label: '진행 중', tone: 'brand' },
};

/** 걸린 시간(분). 진행 중이면 null */
export function patrolMinutes(p: PatrolSummary) {
  if (!p.endedAt) return null;
  return Math.max(1, Math.round((new Date(p.endedAt).getTime() - new Date(p.startedAt).getTime()) / 60000));
}

/** 목록 한 줄 요약: 24분 · 수거 6 · 오류 1 */
export function patrolMeta(p: PatrolSummary) {
  if (p.result === 'missed') return '시작하지 못했어요';
  if (p.result === 'running') return `진행 중 · 수거 ${p.pickups}`;
  const parts = [`${patrolMinutes(p)}분`, `수거 ${p.pickups}`];
  if (p.failed) parts.push(`못 주움 ${p.failed}`);
  if (p.errors) parts.push(`오류 ${p.errors}`);
  return parts.join(' · ');
}

/** 지도 위 안내: 16:00 순찰 · 24분 · 수거 6 */
export function patrolHeadline(
  p: PatrolSummary | undefined,
  path: PatrolPath | null | undefined,
  patrols: PatrolSummary[] | undefined,
) {
  if (patrols && patrols.length === 0) return '이 날은 순찰이 없었어요';
  if (!p) return '순찰 기록을 불러오고 있어요';
  const time = `${formatTime(new Date(p.startedAt))} 순찰`;
  if (p.result === 'running') return `${time} · 진행 중이에요. 끝나면 경로가 보여요`;
  if (p.result === 'missed') return `${time} · 시작하지 못했어요`;
  if (path && pathCoords(path).length < 2) return `${time} · 이동 기록이 없어요`;
  return `${time} · ${patrolMinutes(p)}분 · 수거 ${p.pickups}`;
}

/** 위경도가 있는 점만 지도 좌표로 */
/** 위경도가 있으면 지도 좌표로, 없으면 null (공원 기준점이 없던 때) */
export function geoOf(p: { latitude: number | null; longitude: number | null }): LatLng | null {
  return p.latitude != null && p.longitude != null ? { latitude: p.latitude, longitude: p.longitude } : null;
}

export function pathCoords(path: PatrolPath | null | undefined): LatLng[] {
  return (path?.points ?? []).flatMap((p) => geoOf(p) ?? []);
}

const ERROR_TEXT: Record<string, string> = {
  path_blocked: '길이 막혀 멈춤',
  pick_failed_repeatedly: '여러 번 줍지 못해 멈춤',
  low_battery: '배터리 부족으로 멈춤',
  return_failed: '복귀하지 못함',
  device_failure: '장치 문제로 멈춤',
};
export const errorText = (code: string) => ERROR_TEXT[code] ?? '오류로 멈춤';
