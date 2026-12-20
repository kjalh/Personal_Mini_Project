import { useEffect, useState } from 'react';

import { getCameraUrl } from '@/api/robotProtocol';

/** 로봇 전환·화면 이탈 뒤 도착한 응답은 버려요. */
export function useRobotCamera(robotId: string | undefined, attempt: number): { url?: string; error?: string } {
  const [state, setState] = useState<{ robotId?: string; attempt: number; url?: string; error?: string }>({
    attempt: -1,
  });
  useEffect(() => {
    if (!robotId) return;
    let alive = true;
    const timer = setTimeout(() => {
      if (alive) {
        alive = false;
        setState({ robotId, attempt, error: '카메라 연결 시간이 초과됐어요.' });
      }
    }, 15000);
    getCameraUrl(robotId).then(
      ({ url }) => {
        if (!alive) return;
        clearTimeout(timer);
        try {
          const parsed = new URL(url);
          if (!['http:', 'https:'].includes(parsed.protocol)) throw new Error();
          setState({ robotId, attempt, url });
        } catch {
          setState({ robotId, attempt, error: '카메라 주소가 올바르지 않아요.' });
        }
      },
      (error: Error) => {
        clearTimeout(timer);
        if (alive) setState({ robotId, attempt, error: error.message || '카메라에 연결하지 못했어요.' });
      },
    );
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [robotId, attempt]);
  return state.robotId === robotId && state.attempt === attempt ? state : {};
}
