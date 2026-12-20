import { getDailyReport, getPeriodReport } from '@/api/reports';
import type { PeriodReport } from '@/api/reports';
import type { DailyReport } from '@/api/types';

import { useApi } from './useApi';

export type ReportData = { kind: 'day'; report: DailyReport } | { kind: 'period'; report: PeriodReport };

/** Date → 'YYYY-MM-DD' (기기 시간 기준) */
const ymd = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

/**
 * A-10 보고. from · to는 날짜(0시)예요. to는 포함하지 않아요.
 * 하루(daily)는 서버 일일 보고(GET /reports/{date}), 그 밖의 기간은 로봇 기록을 모아 앱에서 계산해요.
 */
export function useReport(from: Date, to: Date, daily: boolean) {
  const fromMs = from.getTime();
  const toMs = to.getTime();
  return useApi<ReportData>(
    () =>
      daily
        ? getDailyReport(ymd(new Date(fromMs))).then((report) => ({ kind: 'day' as const, report }))
        : getPeriodReport(new Date(fromMs), new Date(toMs)).then((report) => ({ kind: 'period' as const, report })),
    [fromMs, toMs, daily],
  );
}
