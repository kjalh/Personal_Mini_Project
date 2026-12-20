import type { DebugFrame, Detection } from '@/api/robotProtocol';

export function frameIsFresh(frame: DebugFrame | null, now: number) {
  if (!frame) return false;
  const time = frame.occurred_at ? Date.parse(frame.occurred_at) : frame.stamp.sec * 1000 + frame.stamp.nanosec / 1e6;
  return Number.isFinite(time) && now - time >= -30000 && now - time <= 10000;
}

/** Collected means the pickup was recorded. It is not evidence of a later unload. */
export function taskCollections(detections: Detection[], taskId: string | null | undefined) {
  if (!taskId) return null;
  const items = detections.filter((item) => item.taskId === taskId && item.pickupResult === 'collected');
  return {
    right: items.filter((item) => item.material === 'general' || item.material === 'glass').length,
    left: items.filter((item) => item.material === 'plastic' || item.material === 'can').length,
    total: items.length,
  };
}

/** Link a fresh physical report to the selected patrol, even after it ends. */
export function sortMetric(frame: DebugFrame | null, taskId: string | null, live: boolean) {
  const unknown = { value: '완료 미확인', note: '배출 결과 대기 중' };
  if (!live || !frame || !taskId) return unknown;
  if (frame.phase === 'sorting_bins') return { value: '진행 중', note: '분리수거장에 도착했어요' };
  const prefix = `순찰 #${taskId} · `;
  if (!frame.phase_detail?.startsWith(prefix)) return unknown;
  const note = frame.phase_detail.slice(prefix.length);
  if (frame.phase === 'sort_verified') return { value: '배출 확인', note };
  if (frame.phase === 'sort_partial') return { value: '일부 확인 필요', note };
  return unknown;
}

export const phaseLabels: Record<string, string> = {
  patrolling: '순찰 이동',
  approaching: '쓰레기에 접근',
  confirming: '집기 위치 확인',
  picking: '집기·수납',
  side_retry: '옆으로 이동 후 재시도',
  lidar_recovering: '라이다 복구 대기',
  returning: '분리수거장으로 복귀',
  sorting_bins: '분리배출 진행',
  sort_verified: '분리배출 확인',
  sort_partial: '바구니 확인 필요',
  paused: '일시 정지',
  error: '오류 확인 필요',
  idle: '대기',
};
