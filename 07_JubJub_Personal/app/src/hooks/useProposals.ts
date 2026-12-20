import { getLatestProposalRun, getProposalRun, getProposals } from '@/api/proposals';
import type { ProposalStatus } from '@/api/types';

import { useApi } from './useApi';

/** 로봇의 운영 개선 제안 (최신순). 홈은 { status: 'pending' }, 지난 제안 · 근거 화면은 전체를 불러요. */
export function useProposals(robotId: string | undefined, options: { status?: ProposalStatus; limit?: number } = {}) {
  const { status, limit } = options;
  return useApi(async () => (robotId ? getProposals(robotId, { status, limit }) : []), [robotId, status, limit]);
}

/** 제안을 만든 실행과 단계 (근거 그래프) */
export function useProposalRun(runId: string | undefined) {
  return useApi(async () => (runId ? getProposalRun(runId) : undefined), [runId]);
}

/** 공원의 가장 최근 제안 실행 (이번 주 제안이 없을 때 안내) */
export function useLatestProposalRun() {
  return useApi(() => getLatestProposalRun(), []);
}
