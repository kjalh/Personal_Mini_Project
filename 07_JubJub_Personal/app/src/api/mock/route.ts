// A-04 경로 편집 목업: 지금 쓰는 한강공원 순찰 경로 (공원 경계 안쪽 예시 좌표)
import type { RouteConfig } from '../types';
import { HANGANG_AREA, HANGANG_BOUNDS, HANGANG_SPOTS as S } from './parks';

export const mockRouteConfig: RouteConfig = {
  parkName: '한강공원',
  bounds: HANGANG_BOUNDS,
  area: HANGANG_AREA,
  station: S.station,
  points: [
    { id: 'p1', name: '잔디광장', position: S.lawn },
    { id: 'p2', name: '공연장 앞', position: S.stage },
    { id: 'p3', name: '벤치 쉼터', position: S.bench },
  ],
  // 순찰 시간표는 비워 두고 사용자가 처음부터 추가해요
  schedule: [],
};
