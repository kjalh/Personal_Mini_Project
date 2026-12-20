import type { DebugFrameSnapshot } from '../api/robotProtocol';

/** 로봇 실시간 카메라·탐지·상태 프레임(debug-frame)을 WebSocket으로 받아요. 끊기면 자동 재연결해요. */
export function connectDebugFrame(
  baseUrl: string,
  robotId: string,
  token: string,
  receive: (snapshot: DebugFrameSnapshot) => void,
  onStatus?: (connected: boolean) => void,
) {
  let active = true;
  let socket: WebSocket;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let delay = 1000;

  const connect = () => {
    if (!active) return;
    const current = new WebSocket(
      `${baseUrl.replace(/^http/, 'ws').replace(/\/$/, '')}/ws/robots/${encodeURIComponent(robotId)}/debug-frame`,
    );
    socket = current;
    current.onopen = () => {
      if (!active) return;
      current.send(JSON.stringify({ token }));
      onStatus?.(true);
    };
    current.onmessage = (event) => {
      if (!active || socket !== current) return;
      try {
        const snap = JSON.parse(event.data) as DebugFrameSnapshot;
        if (typeof snap !== 'object' || snap === null || !('frame' in snap)) return;
        delay = 1000;
        receive(snap);
      } catch {
        /* 잘못된 프레임은 무시해요. */
      }
    };
    current.onerror = () => current.close();
    current.onclose = (event) => {
      if (socket === current) onStatus?.(false);
      if (!active || event.code === 4401 || event.code === 4403) return;
      timer = setTimeout(connect, delay);
      delay = Math.min(delay * 2, 30000);
    };
  };

  connect();
  return () => {
    active = false;
    clearTimeout(timer);
    onStatus?.(false);
    socket.close();
  };
}
