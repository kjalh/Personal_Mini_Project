import { useEffect, useState } from 'react';

import { API_URL, observeAuthToken } from '@/api/client';
import type { LivePath, LivePathPoint } from '@/api/robotProtocol';
import type { AssignedRobot, LatLng } from '@/api/types';
import { connectLivePath } from '@/utils/livePathStream';

/** 순찰 중(working · returning · paused)인 로봇만 경로를 받아요. 멈춘 동안에도 남은 경로를 보여 줘요. */
export const isPatrolling = (status: AssignedRobot['status'] | undefined) =>
  status === 'working' || status === 'returning' || status === 'paused';

export function useLivePaths(robotIds: string[]): Record<string, LivePath> {
  const key = robotIds.join(',');
  const [paths, setPaths] = useState<Record<string, LivePath>>({});
  useEffect(() => {
    if (!API_URL || !key) return;
    let active = true;
    let stops: (() => void)[] = [];
    const unsubscribe = observeAuthToken((token) => {
      stops.forEach((stop) => stop());
      stops = [];
      setPaths({});
      if (!token) return;
      stops = key.split(',').map((id) =>
        connectLivePath(API_URL, id, token, (path) => {
          if (active) setPaths((previous) => ({ ...previous, [id]: path }));
        }),
      );
    });
    return () => {
      active = false;
      unsubscribe();
      stops.forEach((stop) => stop());
    };
  }, [key]);
  return Object.fromEntries(robotIds.flatMap((id) => (paths[id] ? [[id, paths[id]]] : [])));
}

export function livePathCoords(points: LivePathPoint[] | undefined): LatLng[] {
  return (points ?? []).flatMap((p) =>
    p.latitude != null && p.longitude != null ? [{ latitude: p.latitude, longitude: p.longitude }] : [],
  );
}
