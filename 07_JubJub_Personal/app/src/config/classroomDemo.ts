/** Full SLAM extent: 9.75 x 10.95 m. Runtime positions use park.bounds only. */
export const classroomDemo = {
  enabled: process.env.EXPO_PUBLIC_CLASSROOM_DEMO_ENABLED !== 'false',
  catalogIds: String(process.env.EXPO_PUBLIC_CLASSROOM_DEMO_CATALOG_ID || '2324')
    .split(',')
    .map((id: string) => id.trim()),
  mapId: 'room-04-team-plan-v1',
  width: 975,
  height: 1095,
  // SLAM (0, 0)의 도면 전체 범위 내 비율. 지점·분리수거장 데이터와 별개예요.
  startRatio: { fx: 1.19 / 9.75, fy: 9.06 / 10.95 },
  // 팀이 SLAM 지도 위에 표시한 벽·책상 줄로 그린 평면도예요 (2026-12-09).
  // SLAM 전체 범위를 200 px/m로 그려서 화면 좌표와 1:1로 겹쳐요 (보정 구간 없음).
  floorplanImage: require('../../assets/classroom-demo/room-04-plan.png'),
  imageRegistration: {
    width: 1950,
    height: 2190,
    x: { source: [0, 1950], target: [0, 975] },
    y: { source: [0, 2190], target: [0, 1095] },
  },
  pollMs: 500,
  animationMs: 450,
};
