// 지난 순찰 API (A-02 지도 - 지난 순찰). 서버 경로는 members/han-hyewon/patrol-path-handoff.md 6장이에요.
import { toDateKey } from '@/utils/date';

import { mockFor, mockResponse, request } from './client';
import { mockPatrolPath, mockPatrols } from './mock/patrols';
import type { LatLng, PatrolPath, PatrolSummary } from './types';

/** GET /patrols?date=YYYY-MM-DD: 그날(한국 시간) 순찰 목록. 최신이 먼저예요. */
export function getPatrols(date: Date): Promise<PatrolSummary[]> {
  const key = toDateKey(date);
  if (mockFor('patrols')) {
    try {
      return mockResponse(mockPatrols(key));
    } catch (e) {
      return Promise.reject(e);
    }
  }
  return request(`/patrols?date=${key}`);
}

/**
 * GET /patrols/{id}/path: 순찰 하나의 경로 · 탐지 · 오류.
 * planned는 목업에서만 써요 (지금 저장된 순찰 경로를 따라 목업 경로를 만들어요).
 */
export function getPatrolPath(id: string, planned: LatLng[]): Promise<PatrolPath> {
  return mockFor('patrols')
    ? mockResponse(mockPatrolPath(id, planned))
    : request(`/patrols/${encodeURIComponent(id)}/path`);
}
