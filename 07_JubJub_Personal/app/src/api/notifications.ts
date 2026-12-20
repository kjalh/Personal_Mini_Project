// 알림 API (A-05 알림 목록, A-06 알림 상세). 서버: server/app/routers/notifications.py
import AsyncStorage from '@react-native-async-storage/async-storage';

import { localizeRobotErrors } from '@/utils/labels';

import { ApiError, mockFor, mockResponse, request } from './client';
import { mockNotifications } from './mock/notifications';
import type { AppNotification, LatLng, NotificationStatus, NotificationType } from './types';

/** 서버 알림 응답 (NotificationResponse) */
type ServerNotification = {
  id: string;
  type: string;
  title: string;
  body: string;
  parkId: string | null;
  robotId: string | null;
  position: LatLng | null;
  occurredAt: string;
  isRead: boolean;
};

/** 서버 알림 종류 → 앱 알림 종류 (필터 · 아이콘). 모르는 종류는 'other'로 보여요. */
const SERVER_TYPE: Record<string, NotificationType> = {
  robot_error: 'robotError',
  low_battery: 'lowBattery',
  unpickable: 'unpickable',
  patrol_missed: 'patrol',
  patrol_returning: 'patrol',
  patrol_completed: 'patrol',
  patrol_stopped: 'patrol',
  patrol_aborted: 'patrol',
  point_skipped: 'missedPoint',
  robot_offline: 'robotError',
  robotAssignmentApproved: 'robotAssignment',
  robotAssignmentRejected: 'robotAssignment',
  daily_report: 'dailyReport',
};

/** '11:02', 어제면 '어제 22:00', 그보다 전이면 '11월 18일 09:50' */
function displayTime(iso: string, now = new Date()) {
  const d = new Date(iso);
  const time = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86400000);
  if (diff === 0) return time;
  if (diff === 1) return `어제 ${time}`;
  return `${d.getMonth() + 1}월 ${d.getDate()}일 ${time}`;
}

export function toAppNotification(n: ServerNotification): AppNotification {
  const type = SERVER_TYPE[n.type] ?? 'other';
  // 로봇 오류 알림은 서버가 본문에 오류 코드(path_blocked 등)를 그대로 넣어서 한국어로 바꿔요
  const body = localizeRobotErrors(n.body);
  return {
    id: n.id,
    type,
    status: n.isRead ? 'acked' : 'new',
    title: localizeRobotErrors(n.title),
    place: body,
    body,
    time: displayTime(n.occurredAt),
    // 확인하지 않은 로봇 오류는 맨 위에 고정해요
    pinned: type === 'robotError' && !n.isRead,
    robotId: n.robotId,
    position: n.position,
    occurredAt: n.occurredAt,
  };
}

/** 한 번에 불러오는 최대 개수 (서버 최대 100) */
const PAGE = 100;

/** 알림 탭에 남겨 두는 최대 개수. 넘으면 오래된 것부터 지워요. */
export const MAX_KEPT_NOTIFICATIONS = 5;

// 서버에 알림 삭제 API가 없어서, 지운 알림 id를 이 기기에 저장해 두고 목록에서 빼요.
const HIDDEN_KEY = 'jubjub:notifications:hidden';
let hiddenIds: Set<string> | null = null;

async function loadHidden(): Promise<Set<string>> {
  if (hiddenIds) return hiddenIds;
  try {
    const saved = await AsyncStorage.getItem(HIDDEN_KEY);
    hiddenIds = new Set(saved ? (JSON.parse(saved) as string[]) : []);
  } catch {
    hiddenIds = new Set();
  }
  return hiddenIds;
}

async function saveHidden(ids: Set<string>) {
  hiddenIds = ids;
  await AsyncStorage.setItem(HIDDEN_KEY, JSON.stringify([...ids])).catch(() => {});
}

/**
 * 지운 알림을 빼고 최신 5개만 남겨요. list는 최신순이에요 (서버 정렬: occurred_at 내림차순).
 * 5개를 넘는 오래된 알림은 지운 것으로 기록해서, 하나를 지워도 예전 알림이 다시 올라오지 않아요.
 */
async function keepLatest(list: AppNotification[]): Promise<AppNotification[]> {
  const hidden = await loadHidden();
  const visible = list.filter((n) => !hidden.has(n.id));
  const kept = visible.slice(0, MAX_KEPT_NOTIFICATIONS);
  const dropped = visible.slice(MAX_KEPT_NOTIFICATIONS);
  // 서버 목록에서 빠진 id는 더 기억할 필요가 없어요 (저장 공간이 계속 늘지 않게)
  const onServer = new Set(list.map((n) => n.id));
  const next = new Set([...hidden].filter((id) => onServer.has(id)));
  dropped.forEach((n) => next.add(n.id));
  if (next.size !== hidden.size || dropped.length > 0) await saveHidden(next);
  return kept;
}

/** 알림 탭에서 지우기 (스와이프). 이 기기에서만 지워요. */
export async function deleteNotification(id: string): Promise<void> {
  const hidden = await loadHidden();
  await saveHidden(new Set(hidden).add(id));
}

/**
 * GET /notifications. type을 주면 그 종류만 보여요.
 * 앱 종류 하나가 서버 종류 여러 개(배정 승인 · 반려)에 해당해서, 거르기는 앱에서 해요.
 */
export async function getNotifications(type?: NotificationType): Promise<AppNotification[]> {
  const all = mockFor('notifications')
    ? await mockResponse([...mockNotifications])
    : (await request<ServerNotification[]>(`/notifications?limit=${PAGE}`)).map(toAppNotification);
  // 최신 5개는 유형과 관계없이 전체에서 골라요. 유형 필터는 그 5개 안에서 걸러요.
  const kept = await keepLatest(all);
  return kept.filter((n) => !type || n.type === type);
}

/** GET /notifications/{id} */
export async function getNotification(id: string): Promise<AppNotification> {
  if (mockFor('notifications')) {
    const found = mockNotifications.find((n) => n.id === id);
    return found ? mockResponse(found) : Promise.reject(new ApiError(404, '알림을 찾을 수 없어요', 'not_found'));
  }
  return toAppNotification(await request<ServerNotification>(`/notifications/${encodeURIComponent(id)}`));
}

/**
 * 하단 탭 배지. 알림 탭에 남아 있는 알림(최신 5개, 지운 것 제외) 중 확인 안 한 것만 세요.
 * 서버 GET /notifications/unread-count는 지우거나 밀려난 알림까지 세서 쓰지 않아요.
 */
export async function getUnreadCount(): Promise<number> {
  return (await getNotifications()).filter((n) => n.status === 'new').length;
}

// 목업에서는 메모리의 상태를 바꿔서, 다시 불러오면 화면에 반영돼요.
function setMockStatus(id: string, status: NotificationStatus) {
  const found = mockNotifications.find((n) => n.id === id);
  if (found) found.status = status;
  return mockResponse(undefined);
}

/** PATCH /notifications/{id}/read: 읽음(확인) 처리 */
export async function ackNotification(id: string): Promise<void> {
  if (mockFor('notifications')) return setMockStatus(id, 'acked');
  await request(`/notifications/${encodeURIComponent(id)}/read`, { method: 'PATCH' });
}
