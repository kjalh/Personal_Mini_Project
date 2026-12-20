import type { AssignedRobot, LatLng, ParkBounds, RouteConfig } from '@/api/types';
import { fromBoundsRatio, toBoundsRatio } from '@/utils/geo';

export type CanvasSize = { width: number; height: number };
export type CanvasPoint = { x: number; y: number };
export type ReferenceTarget = { id: string; name: string; kind: 'station' | 'point'; position: LatLng };

/** 웹 onPress는 MouseEvent라 locationX가 없어요. 현재 지도 영역을 기준으로 계산해요. */
export function mapPressPoint(
  nativeEvent: { locationX?: number; locationY?: number; clientX?: number; clientY?: number },
  currentTarget: unknown,
  viewport: CanvasSize,
): CanvasPoint | null {
  const target = currentTarget as {
    getBoundingClientRect?: () => { left: number; top: number; width: number; height: number };
  } | null;
  if (
    typeof target?.getBoundingClientRect === 'function' &&
    Number.isFinite(nativeEvent.clientX) &&
    Number.isFinite(nativeEvent.clientY)
  ) {
    const rect = target.getBoundingClientRect();
    if (!(rect.width > 0 && rect.height > 0)) return null;
    return {
      x: ((nativeEvent.clientX! - rect.left) * viewport.width) / rect.width,
      y: ((nativeEvent.clientY! - rect.top) * viewport.height) / rect.height,
    };
  }
  return Number.isFinite(nativeEvent.locationX) && Number.isFinite(nativeEvent.locationY)
    ? { x: nativeEvent.locationX!, y: nativeEvent.locationY! }
    : null;
}

export function geoToCanvas(bounds: ParkBounds, map: CanvasSize, point: LatLng) {
  const { fx, fy } = toBoundsRatio(bounds, point);
  return {
    x: fx * map.width,
    y: fy * map.height,
    inside: Number.isFinite(fx) && Number.isFinite(fy) && fx >= 0 && fx <= 1 && fy >= 0 && fy <= 1,
  };
}

export function canvasPointToGeo(bounds: ParkBounds, map: CanvasSize, viewport: CanvasSize, point: CanvasPoint) {
  const scale = Math.min(viewport.width / map.width, viewport.height / map.height);
  if (!(scale > 0) || !Number.isFinite(scale)) return null;
  const fx = (point.x - (viewport.width - map.width * scale) / 2) / (map.width * scale);
  const fy = (point.y - (viewport.height - map.height * scale) / 2) / (map.height * scale);
  return fx >= 0 && fx <= 1 && fy >= 0 && fy <= 1 ? fromBoundsRatio(bounds, fx, fy) : null;
}

export function isRobotFresh(robot: AssignedRobot | undefined, now: number) {
  if (!robot || robot.status === 'offline' || robot.lat == null || robot.lng == null) return false;
  const time = robot.lastSeenAt ? Date.parse(robot.lastSeenAt) : NaN;
  return Number.isFinite(time) && now - time <= 10000 && now - time >= -30000;
}

export function referenceTargets(route: RouteConfig): ReferenceTarget[] {
  return [
    ...(route.station
      ? [
          {
            id: `station:${route.defaultStationId ?? 'home'}`,
            name: '분리수거장',
            kind: 'station' as const,
            position: route.station,
          },
        ]
      : []),
    ...route.points.map((point) => ({ ...point, kind: 'point' as const })),
  ];
}
