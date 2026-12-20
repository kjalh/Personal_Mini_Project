// API 9-2·9-3: 서버 에이전트의 실제 실행 기록을 조회해요.
import { API_URL, ApiError, request } from './client';
import type { Decision, DecisionDetail, DecisionType } from './types';

function live<T>(path: string): Promise<T> {
  if (!API_URL) {
    return Promise.reject(new ApiError(503, '서버 연결을 설정한 뒤 판단 기록을 볼 수 있어요', 'live_api_required'));
  }
  return request<T>(path);
}

/** GET /logs?type=&limit= */
export function getDecisions(options: { type?: DecisionType; limit?: number } = {}): Promise<Decision[]> {
  const query = new URLSearchParams();
  if (options.type) query.set('type', options.type);
  if (options.limit !== undefined) query.set('limit', String(options.limit));
  const suffix = query.toString();
  return live(`/logs${suffix ? `?${suffix}` : ''}`);
}

/** GET /logs/{id} */
export function getDecision(id: string): Promise<DecisionDetail> {
  return live(`/logs/${encodeURIComponent(id)}`);
}
