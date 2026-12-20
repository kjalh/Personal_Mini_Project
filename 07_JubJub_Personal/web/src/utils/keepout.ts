// SLAM 지도 금지구역 화면(W-05)에서 쓰는 계산이에요. 화면 없이 테스트할 수 있게 따로 둬요.
import type { Keepout, KeepoutRect, KeepoutReview, KeepoutSource, KeepoutStatus, SlamMap } from '../api/admin';

export const SOURCE_LABEL: Record<KeepoutSource, string> = {
  auto: '자동 계산',
  agent: '에이전트 검토',
  manual: '관리자 수정',
};
export const STATUS_LABEL: Record<KeepoutStatus, string> = {
  proposed: '확인 대기',
  applied: '적용 중',
  dismissed: '무시함',
  replaced: '대체됨',
};

/** SLAM 좌표(m) 사각형을 지도 그림 픽셀 좌표로 바꿔요. 그림은 위쪽이 y가 큰 쪽이에요 (PGM과 같아요). */
export function toPixels(rect: KeepoutRect, map: Pick<SlamMap, 'resolution' | 'origin' | 'height'>) {
  const [ox, oy] = map.origin;
  return {
    x: (rect.x0 - ox) / map.resolution,
    y: map.height - (rect.y1 - oy) / map.resolution,
    width: (rect.x1 - rect.x0) / map.resolution,
    height: (rect.y1 - rect.y0) / map.resolution,
  };
}

/** 막는 바닥 칸 수를 m²로 바꿔요 (소수 한 자리). */
export const blockedArea = (cells: number, resolution: number) => Math.round(cells * resolution ** 2 * 10) / 10;

/** 처음 보여 줄 금지구역: 확인 대기 중 가장 최근 것 → 적용 중인 것 → 가장 최근 것이에요. */
export function initialKeepout(keepouts: Keepout[]): Keepout | undefined {
  return keepouts.find((k) => k.status === 'proposed') ?? keepouts.find((k) => k.status === 'applied') ?? keepouts[0];
}

/** 에이전트 설명이 가리키는 번호의 기준이 되는 자동 후보예요 (같은 지도의 auto, 가장 최근). */
export const autoCandidates = (keepouts: Keepout[]) => keepouts.find((k) => k.source === 'auto');

/** 자동 후보와 비교한 막는 바닥 차이 문장이에요. 같으면 빈 문자열이에요. */
export function areaChange(keepout: Keepout, auto: Keepout | undefined, resolution: number): string {
  if (!auto || auto.id === keepout.id) return '';
  const diff = blockedArea(keepout.blockedCells - auto.blockedCells, resolution);
  if (diff === 0) return '자동 후보와 막는 넓이가 같아요';
  return `자동 후보보다 ${Math.abs(diff)}m² ${diff < 0 ? '덜' : '더'} 막아요`;
}

/** 검토 상태 안내예요. 끝난 검토(done)는 제안 카드에 설명이 보여서 따로 알리지 않아요. */
export function reviewNotice(review: KeepoutReview | null): { tone: 'info' | 'warn'; text: string } | null {
  if (!review || review.status === 'done') return null;
  if (review.status === 'running') {
    return {
      tone: 'info',
      text: '검토 에이전트가 자동 후보를 보고 있어요. 보통 15초쯤 걸리고, 끝나면 여기에 제안이 생겨요.',
    };
  }
  return { tone: 'warn', text: review.summary || '검토하지 못했어요. 자동 후보는 그대로 쓸 수 있어요.' };
}
