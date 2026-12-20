// 운영 개선 제안 API (API 명세서 9-4 ~ 9-7). A-01 홈 "이번 주 제안", 제안 근거, 지난 제안 화면에서 써요.
// 제안을 만든 실행(판단 로그 GET /logs)도 근거 그래프 · 빈 화면 안내에 쓰여서 여기서 함께 불러요.
import { ApiError, mockFor, mockResponse, request } from './client';
import { mockProposalRuns, mockProposals } from './mock/proposals';
import type { Proposal, ProposalGenerateStarted, ProposalRun, ProposalStatus } from './types';

/** GET /robots/{robotId}/proposals?status=&limit= : 최신순 */
export function getProposals(
  robotId: string,
  options: { status?: ProposalStatus; limit?: number } = {},
): Promise<Proposal[]> {
  const { status, limit } = options;
  if (mockFor('proposals')) {
    const list = mockProposals
      .filter((p) => !status || p.status === status)
      .map((p) => ({ ...p, robotId }))
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt));
    return mockResponse(limit ? list.slice(0, limit) : list);
  }
  const query = new URLSearchParams();
  if (status) query.set('status', status);
  if (limit) query.set('limit', String(limit));
  return request(`/robots/${encodeURIComponent(robotId)}/proposals?${query.toString()}`);
}

/** POST /robots/{robotId}/proposals/generate : 에이전트를 지금 돌려요 (202). 끝나면 목록에 제안이 생겨요. */
export function generateProposals(robotId: string): Promise<ProposalGenerateStarted> {
  if (mockFor('proposals')) return mockResponse({ runId: 'run1', status: 'running' as const });
  return request(`/robots/${encodeURIComponent(robotId)}/proposals/generate`, { method: 'POST' });
}

/**
 * POST /proposals/{id}/apply : 제안을 적용해요.
 * 그사이 경로 · 시간표가 바뀌어 쓸 수 없으면 서버가 만료로 바꾸고 409(proposal_outdated)를 돌려줘요.
 */
export function applyProposal(id: string): Promise<Proposal> {
  if (mockFor('proposals')) return decideMock(id, 'applied');
  return request(`/proposals/${encodeURIComponent(id)}/apply`, { method: 'POST' });
}

/** POST /proposals/{id}/dismiss : 제안을 무시해요. 사유는 0~100자, 없어도 돼요. */
export function dismissProposal(id: string, reason?: string): Promise<Proposal> {
  if (mockFor('proposals')) return decideMock(id, 'dismissed', reason);
  return request(`/proposals/${encodeURIComponent(id)}/dismiss`, {
    method: 'POST',
    body: JSON.stringify(reason ? { reason } : {}),
  });
}

/** GET /logs?type=proposal&limit=1 : 공원의 가장 최근 제안 실행 (제안이 없을 때 안내에 써요) */
export async function getLatestProposalRun(): Promise<ProposalRun | null> {
  if (mockFor('proposals')) return mockResponse(mockProposalRuns[0] ?? null);
  const runs = await request<ProposalRun[]>('/logs?type=proposal&limit=1');
  return runs[0] ?? null;
}

/** GET /logs/{runId} : 제안을 만든 실행과 단계 (근거 그래프에 도구 결과를 써요) */
export function getProposalRun(runId: string): Promise<ProposalRun> {
  if (mockFor('proposals')) {
    const run = mockProposalRuns.find((r) => r.id === runId);
    return run ? mockResponse(run) : Promise.reject(new ApiError(404, '판단 로그를 찾을 수 없어요', 'log_not_found'));
  }
  return request(`/logs/${encodeURIComponent(runId)}`);
}

/** 목업: 대기 중인 제안만 적용 · 무시할 수 있어요 (서버와 같은 409) */
function decideMock(id: string, status: 'applied' | 'dismissed', reason?: string): Promise<Proposal> {
  const proposal = mockProposals.find((p) => p.id === id);
  if (!proposal) return Promise.reject(new ApiError(404, '제안을 찾을 수 없어요', 'proposal_not_found'));
  if (proposal.status !== 'pending')
    return Promise.reject(new ApiError(409, '이미 처리한 제안이에요', 'proposal_not_pending'));
  proposal.status = status;
  proposal.dismissReason = status === 'dismissed' ? reason?.trim() || null : null;
  proposal.decidedAt = new Date().toISOString();
  return mockResponse(proposal);
}
