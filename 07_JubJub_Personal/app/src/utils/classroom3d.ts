import type { AssignedRobot, LatLng, ParkBounds } from '@/api/types';

export type Classroom3dInput = {
  bounds: ParkBounds;
  robots: AssignedRobot[];
  selectedRobotId?: string;
  now: number;
  planned?: LatLng[];
  patrolRoute?: LatLng[];
  markers?: { id: string; kind: string; position: LatLng }[];
  detections?: { id: string; position: LatLng }[];
};
/** Same full-map registration as the 2D plan: origin [-1.19, -1.89], 9.75 x 10.95 m. */
export function classroom3dPayload(input: Classroom3dInput) {
  const { bounds } = input;
  const point = (p: LatLng) => {
    const fx = (p.longitude - bounds.southWest.longitude) / (bounds.northEast.longitude - bounds.southWest.longitude);
    const fy = (p.latitude - bounds.southWest.latitude) / (bounds.northEast.latitude - bounds.southWest.latitude);
    if (!Number.isFinite(fx) || !Number.isFinite(fy) || fx < 0 || fx > 1 || fy < 0 || fy > 1) return null;
    return { x: fx * 9.75 - 1.19, y: fy * 10.95 - 1.89 };
  };
  const line = (points: LatLng[] = []) => points.map(point).filter((p) => p !== null);
  const selected = input.robots.find((r) => r.id === input.selectedRobotId);
  const position =
    selected?.lat != null && selected.lng != null ? point({ latitude: selected.lat, longitude: selected.lng }) : null;
  const age = input.now - Date.parse(selected?.lastSeenAt ?? '');
  return {
    type: 'classroom-live',
    robot:
      position && selected
        ? {
            ...position,
            yaw: Number.isFinite(selected.slamYaw) ? selected.slamYaw : 0,
            fresh: selected.status !== 'offline' && Number.isFinite(age) && age <= 10000 && age >= -30000,
          }
        : null,
    plan: line(input.planned),
    route: line(input.patrolRoute),
    markers: (input.markers ?? []).flatMap((m) => {
      const p = point(m.position);
      return p ? [{ ...p, kind: m.kind }] : [];
    }),
    detections: (input.detections ?? []).flatMap((m) => {
      const p = point(m.position);
      return p ? [p] : [];
    }),
  };
}
