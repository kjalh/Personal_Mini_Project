import { useEffect, useState } from 'react';

import { API_URL, observeAuthToken } from '@/api/client';
import type { DebugFrame } from '@/api/robotProtocol';
import { connectDebugFrame } from '@/utils/debugFrameStream';

/** 지도 '모니터링' 탭이 열려 있을 때만 해당 로봇의 실시간 카메라·상태 스트림을 구독해요. */
export function useDebugFrame(robotId: string | undefined, enabled: boolean) {
  const [frame, setFrame] = useState<DebugFrame | null>(null);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    if (!API_URL || !robotId || !enabled) return;
    let active = true;
    let stop: (() => void) | undefined;
    const unsubscribe = observeAuthToken((token) => {
      stop?.();
      stop = undefined;
      setFrame(null);
      setConnected(false);
      if (!token) return;
      stop = connectDebugFrame(
        API_URL,
        robotId,
        token,
        (snap) => {
          if (active) setFrame(snap.frame);
        },
        (isOpen) => {
          if (active) setConnected(isOpen);
        },
      );
    });
    return () => {
      active = false;
      unsubscribe();
      stop?.();
    };
  }, [robotId, enabled]);

  const active = Boolean(API_URL && robotId && enabled);
  return { frame: active ? frame : null, connected: active ? connected : false };
}
