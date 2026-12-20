import { useMemo } from 'react';

import { getPatrolPath, getPatrols } from '@/api/patrols';
import type { LatLng, PatrolPath } from '@/api/types';
import { toDateKey } from '@/utils/date';

import { useApi } from './useApi';

/**
 * A-02 지도 - 지난 순찰: 고른 날의 순찰 목록. enabled가 false면 부르지 않아요.
 * 진행 중인 순찰이 끝나면 보이게 1분마다 다시 불러와요. 날짜를 바꾼 직후에는 이전 날 목록을 돌려주지 않아요.
 */
export function usePatrols(date: Date, enabled = true) {
  const key = toDateKey(date);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const day = useMemo(() => date, [key]);
  const result = useApi(
    () => (enabled ? getPatrols(day).then((items) => ({ key, items })) : Promise.resolve(null)),
    [day, key, enabled],
    { refreshMs: enabled ? 60000 : undefined },
  );
  return { ...result, data: result.data?.key === key ? result.data.items : undefined };
}

/** A-02 지도 - 지난 순찰: 고른 순찰의 경로. id가 없으면 부르지 않고, 다른 순찰 경로는 돌려주지 않아요. */
export function usePatrolPath(id: string | undefined, planned: LatLng[]) {
  // 계획 경로는 지도를 다시 불러올 때마다 새 배열이 와요. 좌표가 같으면 다시 부르지 않게 글자로 비교해요.
  const plannedKey = planned.map((p) => `${p.latitude},${p.longitude}`).join(';');
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const stablePlanned = useMemo(() => planned, [plannedKey]);
  const result = useApi<PatrolPath | null>(
    () => (id ? getPatrolPath(id, stablePlanned) : Promise.resolve(null)),
    [id, stablePlanned],
  );
  return { ...result, data: id && result.data?.taskId === id ? result.data : null };
}
