import { getRobotErrorList } from '@/api/reports';

import { useApi } from './useApi';

/** A-10 보고: 기간 안의 로봇 오류 목록 (최신순). from · to는 날짜(0시), to는 포함하지 않아요. */
export function useRobotErrorList(from: Date, to: Date) {
  const fromMs = from.getTime();
  const toMs = to.getTime();
  return useApi(() => getRobotErrorList(new Date(fromMs), new Date(toMs)), [fromMs, toMs]);
}
