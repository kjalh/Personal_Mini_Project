// A-02 지도 - 지난 순찰: 날짜 · 그날 순찰 목록 · 고른 순찰. 실외 공원 지도와 실내 시연 지도가 같이 써요.
// 경로는 고른 순찰의 계획 경로를 안 뒤에 usePatrolPath로 따로 불러요.
import { useState } from 'react';

import { usePatrols } from '@/hooks/usePatrols';

import { startOfDay } from './pastPatrol';

/** @param active 지난 순찰 칩을 골랐을 때만 불러와요. */
export function usePastPatrol(active: boolean) {
  const [today] = useState(() => startOfDay(new Date()));
  const [date, setDate] = useState(today);
  const [picked, setPicked] = useState<string>();
  const list = usePatrols(date, active);
  const patrols = list.data;
  // 처음에는 경로가 있는 가장 최근 순찰을 골라 둬요
  const selected = patrols?.find((p) => p.id === picked) ?? patrols?.find((p) => p.hasPath) ?? patrols?.[0];
  return {
    today,
    date,
    changeDate: (d: Date) => {
      setDate(startOfDay(d));
      setPicked(undefined);
    },
    patrols,
    error: list.error,
    reload: list.reload,
    refresh: list.refresh,
    selected,
    select: setPicked,
  };
}
