// 계정 · 알림 설정 API (C-02 설정)

import { mockFor, mockResponse, request, setAuthToken } from './client';
import { disableDevicePush } from './devicePushSession';
import { mockNotificationSettings, mockProfile } from './mock/account';
import { getMockSession } from './mock/onboarding';
import type { NotificationSettings, Profile } from './types';

/** GET /me */
export function getProfile(): Promise<Profile> {
  return mockFor('me') ? mockResponse(getMockSession().profile ?? mockProfile) : request('/me');
}

/** GET /settings/notifications */
export function getNotificationSettings(): Promise<NotificationSettings> {
  return mockFor('settings') ? mockResponse(mockNotificationSettings) : request('/settings/notifications');
}

/** PATCH /settings/notifications: 바꾼 항목만 보내요 */
export function updateNotificationSettings(patch: Partial<NotificationSettings>): Promise<NotificationSettings> {
  if (mockFor('settings')) {
    Object.assign(mockNotificationSettings, patch);
    return mockResponse(mockNotificationSettings);
  }
  return request('/settings/notifications', { method: 'PATCH', body: JSON.stringify(patch) });
}

/** 로그아웃: 저장한 토큰을 지워요. 서버 로그아웃 경로는 API 명세서(KAN-23)가 나오면 붙여요. */
export async function logout(): Promise<void> {
  await disableDevicePush();
  setAuthToken(null);
  return Promise.resolve();
}
