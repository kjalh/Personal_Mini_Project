import { request } from './client';

let registered: { token: string; accessToken: string } | undefined;

export const devicePushSession = {
  get: () => registered,
  set: (value: { token: string; accessToken: string }) => {
    registered = value;
  },
};

/** 로그아웃 전에 등록을 해제하며 실패하면 로그인 세션을 유지해요. */
export async function disableDevicePush() {
  const current = registered;
  if (!current) return;
  await request('/push-tokens', {
    method: 'DELETE',
    headers: { Authorization: `Bearer ${current.accessToken}` },
    body: JSON.stringify({ token: current.token }),
  });
  if (registered === current) registered = undefined;
}
