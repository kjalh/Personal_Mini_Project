// 일일 보고 목업 (API 명세서 9-1 응답 예시 기준)
import type { DailyReport } from '../types';

const HOURLY = [0, 0, 0, 0, 3, 5, 7, 6, 3, 0, 0, 0];

export const mockReport: DailyReport = {
  date: '2026-11-30',
  summary:
    '순찰 6회 중 5회는 끝까지 돌았고 1회는 시작하지 못했어요. 쓰레기 24개를 주웠고 1개는 줍지 못했어요. 분리수거장에 3번 다녀왔어요.',
  pickups: 24,
  pickSuccessRate: 96.0,
  patrols: 6,
  stationVisits: 3,
  byMaterial: [
    { material: 'plastic', count: 12 },
    { material: 'can', count: 7 },
    { material: 'glass', count: 3 },
    { material: 'general', count: 2 },
  ],
  hourly: HOURLY.map((count, i) => ({
    range: `${String(i * 2).padStart(2, '0')}–${String(i * 2 + 2).padStart(2, '0')}`,
    count,
  })),
  unresolved: [
    { kind: 'unpickable', title: '줍지 못한 쓰레기 1개', body: '11:30:00 유리 · 너무 무거워요' },
    { kind: 'robotError', title: '로봇 오류 1번', body: '10:40:00 길이 막힘 · 나뭇가지' },
    { kind: 'missedPoint', title: '돌지 못한 순찰 지점 1곳', body: '10:20:00 벤치 · 사람이 많아요' },
  ],
  checkPoints: [
    '10시 40분에 나뭇가지로 길이 막혔어요. 해당 구간을 치워 주세요.',
    '10시 20분에 벤치를 사람이 많아 건너뛰었어요. 그 시간대 벤치 주변을 살펴봐 주세요.',
  ],
};
