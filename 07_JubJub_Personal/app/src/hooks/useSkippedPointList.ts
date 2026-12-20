import { getSkippedPointList } from '@/api/reports';

import { useApi } from './useApi';

/** A-10 보고: 기간 안에 건너뛴 순찰 지점 목록 (최신순). from · to는 날짜(0시), to는 포함하지 않아요. */
export function useSkippedPointList(from: Date, to: Date) {
  const fromMs = from.getTime();
  const toMs = to.getTime();
  return useApi(() => getSkippedPointList(new Date(fromMs), new Date(toMs)), [fromMs, toMs]);
}
