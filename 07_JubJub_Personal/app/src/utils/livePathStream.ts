import type { LivePath } from '../api/robotProtocol';

/** 접속하면 최신 경로를 받고 끊기면 다시 연결해요. 토큰은 첫 메시지로 보내요. */
export function connectLivePath(baseUrl: string, robotId: string, token: string, receive: (path: LivePath) => void) {
  let active = true;
  let socket: WebSocket;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let delay = 1000;
  const connect = () => {
    if (!active) return;
    const current = new WebSocket(
      `${baseUrl.replace(/^http/, 'ws').replace(/\/$/, '')}/ws/robots/${encodeURIComponent(robotId)}/live-path`,
    );
    socket = current;
    current.onopen = () => {
      if (active) current.send(JSON.stringify({ token }));
    };
    current.onmessage = (event) => {
      if (!active || socket !== current) return;
      try {
        const path = JSON.parse(event.data) as LivePath;
        if (!Array.isArray(path.route) || !Array.isArray(path.trail)) return;
        delay = 1000;
        receive(path);
      } catch {
        /* 잘못된 응답은 표시하지 않아요. */
      }
    };
    current.onerror = () => current.close();
    current.onclose = (event) => {
      if (!active || event.code === 4401 || event.code === 4403) return;
      timer = setTimeout(connect, delay);
      delay = Math.min(delay * 2, 30000);
    };
  };
  connect();
  return () => {
    active = false;
    clearTimeout(timer);
    socket.close();
  };
}
