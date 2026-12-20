// A-02 지도 - 지난 순찰 목업. 서버(GET /patrols)가 나오기 전까지 써요.
// 경로는 지금 저장된 순찰 경로(점선)를 따라 조금씩 흔들리게 만들어서, 실외 공원 · 실내 시연 어디서나 지도 안에 그려져요.
import { ApiError } from '../client';
import type { LatLng, PatrolPath, PatrolSummary } from '../types';
import { mockRouteConfig } from './route';

/** 하루 순찰 시각 (목업). 14시는 길이 막혀 중간에 멈춘 순찰이에요. */
const SLOTS = [
  { hour: 16, minutes: 24, result: 'completed', pickups: 6, failed: 0, errors: 0 },
  { hour: 14, minutes: 11, result: 'aborted', pickups: 2, failed: 1, errors: 1 },
  { hour: 10, minutes: 22, result: 'completed', pickups: 4, failed: 1, errors: 0 },
] as const;

const pad = (n: number) => String(n).padStart(2, '0');

/** "2026-12-04" → 그날 0시 (기기 시간대) */
function dayStart(dateKey: string) {
  const [y, m, d] = dateKey.split('-').map(Number);
  return new Date(y, m - 1, d);
}

export function mockPatrols(dateKey: string, now = new Date()): PatrolSummary[] {
  const day = dayStart(dateKey);
  if (day.getTime() > now.getTime()) {
    throw new ApiError(400, '아직 오지 않은 날의 순찰은 볼 수 없어요', 'patrol_date_in_future');
  }
  // 나흘에 하루는 순찰이 없던 날로 보여 줘요 (빈 화면 확인용)
  if (day.getDate() % 4 === 1) return [];
  return SLOTS.flatMap((slot) => {
    const start = new Date(day.getFullYear(), day.getMonth(), day.getDate(), slot.hour, 0);
    if (start.getTime() > now.getTime()) return [];
    const end = new Date(start.getTime() + slot.minutes * 60000);
    const running = end.getTime() > now.getTime();
    return [
      {
        id: `${dateKey}-${pad(slot.hour)}00`,
        robotName: 'Jubi',
        startedAt: start.toISOString(),
        endedAt: running ? null : end.toISOString(),
        result: running ? 'running' : slot.result,
        pickups: slot.pickups,
        failed: slot.failed,
        errors: slot.errors,
        distanceM: running ? null : slot.minutes * 17,
        hasPath: !running,
      },
    ];
  });
}

/** 두 점 사이를 n칸으로 나눠요 */
function between(a: LatLng, b: LatLng, n: number): LatLng[] {
  return Array.from({ length: n }, (_, i) => ({
    latitude: a.latitude + ((b.latitude - a.latitude) * i) / n,
    longitude: a.longitude + ((b.longitude - a.longitude) * i) / n,
  }));
}

/**
 * 목업 경로: 계획 경로(planned)를 촘촘히 나누고, 지도 크기의 2%쯤 흔들어 실제로 다닌 길처럼 보이게 해요.
 * 중간에 멈춘 순찰은 경로의 45%까지만 그리고, 멈춘 자리에 오류를 하나 넣어요.
 */
export function mockPatrolPath(id: string, plannedRoute: LatLng[]): PatrolPath {
  const [dateKey, hhmm] = [id.slice(0, 10), id.slice(11)];
  const slot = SLOTS.find((s) => `${pad(s.hour)}00` === hhmm);
  // 아직 경로를 정하지 않은 목업 계정이면 목업 한강공원 경로를 따라 그려요
  const fallback = mockRouteConfig.points.map((p) => p.position);
  const planned =
    plannedRoute.length > 1
      ? plannedRoute
      : mockRouteConfig.station
        ? [mockRouteConfig.station, ...fallback, mockRouteConfig.station]
        : fallback;
  if (!slot || planned.length < 2) return { taskId: id, points: [], detections: [], errors: [] };
  const lats = planned.map((p) => p.latitude);
  const lngs = planned.map((p) => p.longitude);
  const span = Math.max(Math.max(...lats) - Math.min(...lats), Math.max(...lngs) - Math.min(...lngs));
  const wobble = span * 0.02;
  const dense = [...planned.slice(1).flatMap((p, i) => between(planned[i], p, 8)), planned[planned.length - 1]].map(
    (p, i) => ({
      latitude: p.latitude + Math.sin(i * 1.7) * wobble,
      longitude: p.longitude + Math.cos(i * 1.3) * wobble,
    }),
  );
  const stopped = slot.result !== 'completed';
  const used = stopped ? dense.slice(0, Math.max(2, Math.round(dense.length * 0.45))) : dense;
  const start = dayStart(dateKey);
  start.setHours(slot.hour);
  const step = (slot.minutes * 60000) / Math.max(1, used.length - 1);
  const at = (i: number) => new Date(start.getTime() + i * step).toISOString();
  const points = used.map((p, i) => ({ t: at(i), x: null, y: null, ...p }));
  const pick = (i: number) => used[Math.min(used.length - 1, i)];
  const last = used[used.length - 1];
  return {
    taskId: id,
    points,
    detections: slot.failed
      ? [
          {
            id: `${id}-d1`,
            material: 'glass',
            pickupResult: 'failed',
            x: null,
            y: null,
            ...pick(Math.floor(used.length / 3)),
            time: at(4),
          },
        ]
      : [],
    errors: stopped
      ? [{ code: 'path_blocked', action: 'abort', x: null, y: null, ...last, time: at(used.length - 1) }]
      : [],
  };
}
