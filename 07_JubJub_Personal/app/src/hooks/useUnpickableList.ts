import { getUnpickableList } from '@/api/reports';

import { useApi } from './useApi';

/** A-10 보고: 기간 안의 줍지 못한 쓰레기 목록 (최신순). from · to는 날짜(0시), to는 포함하지 않아요. */
export function useUnpickableList(from: Date, to: Date) {
  const fromMs = from.getTime();
  const toMs = to.getTime();
  return useApi(() => getUnpickableList(new Date(fromMs), new Date(toMs)), [fromMs, toMs]);
}
