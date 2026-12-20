import { classroomDemo } from '@/config/classroomDemo';

import { ApiError, mockFor, request } from './client';
import type { AssignedRobot, ManagedPark, RouteConfig } from './types';

export function isClassroomDemoPark(park: ManagedPark | null | undefined) {
  return classroomDemo.enabled && park?.status === 'approved' && classroomDemo.catalogIds.includes(park.catalogId);
}

export async function getClassroomPark(signal?: AbortSignal) {
  if (!classroomDemo.enabled || mockFor('park')) return null;
  const park = await request<ManagedPark>('/park', { signal });
  return isClassroomDemoPark(park) ? park : null;
}

export async function getClassroomRobots(park: ManagedPark, signal?: AbortSignal) {
  if (mockFor('route')) throw new ApiError(503, '실제 로봇 서버에 연결해 주세요.', 'live_robot_api_required');
  const robots = await request<AssignedRobot[]>('/robots', { signal });
  return robots.filter((robot) => robot.parkId === park.id);
}

export async function getClassroomRoute(park: ManagedPark, robotId: string, signal?: AbortSignal) {
  if (mockFor('route')) throw new ApiError(503, '실제 순찰 설정을 불러올 수 없어요.', 'live_robot_api_required');
  const route = await request<RouteConfig>(`/route?robotId=${encodeURIComponent(robotId)}`, { signal });
  if ((route.catalogId && route.catalogId !== park.catalogId) || (route.robotId && route.robotId !== robotId)) {
    throw new ApiError(409, '담당 공원이 변경됐어요. 지도를 다시 열어 주세요.', 'park_changed');
  }
  return route;
}

export function pollClassroomRobots(
  park: ManagedPark,
  onData: (robots: AssignedRobot[]) => void,
  onError: (error: Error) => void,
) {
  let alive = true;
  let controller: AbortController;
  let timer: ReturnType<typeof setTimeout>;
  let deadline: ReturnType<typeof setTimeout>;
  let failures = 0;
  const load = async () => {
    controller = new AbortController();
    deadline = setTimeout(() => controller.abort(), 5000);
    try {
      const robots = await getClassroomRobots(park, controller.signal);
      if (alive) {
        onData(robots);
        failures = 0;
      }
    } catch (e) {
      if (alive) {
        failures++;
        onError(e instanceof Error ? e : new Error('로봇 위치를 불러오지 못했어요.'));
      }
    } finally {
      clearTimeout(deadline);
      if (alive)
        timer = setTimeout(() => void load(), failures ? Math.min(5000, failures * 1000) : classroomDemo.pollMs);
    }
  };
  void load();
  return () => {
    alive = false;
    controller?.abort();
    clearTimeout(timer);
    clearTimeout(deadline);
  };
}
