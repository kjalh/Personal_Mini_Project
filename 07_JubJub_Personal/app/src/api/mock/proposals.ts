// 운영 개선 제안 목업 (Figma A-01 "이번 주 제안" 시안 기준). 서버 주소가 없을 때 써요.
// 적용 · 무시를 누르면 이 목록의 상태를 바꿔서, 홈 · 지난 제안 화면이 실제처럼 바뀌어요.
import type { AgentRunStep, Proposal, ProposalRun } from '../types';

const HOUR = 60 * 60 * 1000;
const DAY = 24 * HOUR;

/** 이번 주 월요일 09:00 (에이전트가 매주 도는 시각) */
function thisMonday() {
  const d = new Date();
  d.setHours(9, 0, 0, 0);
  d.setTime(d.getTime() - ((d.getDay() + 6) % 7) * DAY);
  return d;
}

const RUN_AT = thisMonday().getTime();
const iso = (ms: number) => new Date(ms).toISOString();

export const mockProposals: Proposal[] = [
  {
    id: 'pr1',
    robotId: '1',
    runId: 'run1',
    kind: 'add_schedule',
    title: '주말 14:00 순찰을 더할까요?',
    summary: '주말 오후 2~4시에 쓰레기가 가장 많이 보였는데, 그 시간엔 순찰이 없어요.',
    reason:
      '지난 7일 동안 주말 14–16시에 탐지가 22개로 가장 많았어요. 지금 시간표에는 이 시간대 순찰이 없고, 14:00에 넣어도 기존 시간표와 겹치지 않아요.',
    evidence: [
      { tool: 'basics', key: 'hourly', range: '14–16', weekend: 22, weekday: 6 },
      { tool: 'get_detection_stats', group_by: 'hour', range: '14–16', failed: 4 },
      { tool: 'check_schedule_conflicts', run_at: '14:00', repeat: 'weekends', ok: true, patrol_minutes: 24 },
    ],
    change: { run_at: '14:00', repeat: 'weekends' },
    status: 'pending',
    dismissReason: null,
    createdAt: iso(RUN_AT + 2 * 60 * 1000),
    decidedAt: null,
  },
  {
    id: 'pr2',
    robotId: '1',
    runId: 'run1',
    kind: 'reorder_points',
    title: '벤치 쉼터를 먼저 돌까요?',
    summary: '순서를 바꾸면 한 바퀴가 26분에서 21분으로 줄어요.',
    reason:
      '벤치 쉼터는 분리수거장과 가장 가까운데 지금은 맨 마지막에 들러요. 벤치 쉼터부터 돌면 같은 지점을 모두 들르면서 5분 덜 걸려요.',
    evidence: [
      { tool: 'estimate_patrol', minutes: 21, current_minutes: 26, extra_minutes: -5 },
      { tool: 'basics', key: 'point_stats', point_id: 'p3', detections: 14, skipped: 0 },
    ],
    change: { order: ['p3', 'p1', 'p2'] },
    status: 'pending',
    dismissReason: null,
    createdAt: iso(RUN_AT + 3 * 60 * 1000),
    decidedAt: null,
  },
  {
    id: 'pr3',
    robotId: '1',
    runId: 'run1',
    kind: 'check_point',
    title: '공연장 앞을 한번 봐 주세요',
    summary: '지난 7일 동안 3번 길이 막혀 건너뛰었어요.',
    reason: '공연장 앞은 최근 7일 중 3일 동안 "길이 막혀요"로 건너뛰었어요. 현장에 막힌 곳이 있는지 확인해 주세요.',
    evidence: [{ tool: 'get_point_detail', point_id: 'p2', name: '공연장 앞', skipped: 3, reason: '길이 막혀요' }],
    change: { point_id: 'p2' },
    status: 'pending',
    dismissReason: null,
    createdAt: iso(RUN_AT + 4 * 60 * 1000),
    decidedAt: null,
  },
  // ---------- 지난주 실행 ----------
  {
    id: 'pr4',
    robotId: '1',
    runId: 'run0',
    kind: 'add_schedule',
    title: '평일 12:00 순찰을 더할까요?',
    summary: '평일 점심 시간에 탐지가 많았어요.',
    reason: '지난 7일 평일 12–14시 탐지가 18개였어요.',
    evidence: [{ tool: 'basics', key: 'hourly', range: '12–14', weekday: 18, weekend: 5 }],
    change: { run_at: '12:00', repeat: 'weekdays' },
    status: 'applied',
    dismissReason: null,
    createdAt: iso(RUN_AT - 7 * DAY + 2 * 60 * 1000),
    decidedAt: iso(RUN_AT - 7 * DAY + 3 * HOUR),
  },
  {
    id: 'pr5',
    robotId: '1',
    runId: 'run0',
    kind: 'add_schedule',
    title: '주말 16:00 순찰을 더할까요?',
    summary: '주말 늦은 오후에도 쓰레기가 남아 있었어요.',
    reason: '주말 16–18시 탐지가 12개였어요.',
    evidence: [{ tool: 'basics', key: 'hourly', range: '16–18', weekend: 12, weekday: 3 }],
    change: { run_at: '16:00', repeat: 'weekends' },
    status: 'dismissed',
    dismissReason: '주말 오후는 사람이 많아 순찰이 어려워요',
    createdAt: iso(RUN_AT - 7 * DAY + 3 * 60 * 1000),
    decidedAt: iso(RUN_AT - 7 * DAY + 5 * HOUR),
  },
  {
    id: 'pr6',
    robotId: '1',
    runId: 'run0',
    kind: 'reorder_points',
    title: '잔디광장을 마지막에 돌까요?',
    summary: '순서를 바꾸면 3분 줄어요.',
    reason: '잔디광장을 마지막에 들르면 이동 거리가 줄어요.',
    evidence: [{ tool: 'estimate_patrol', minutes: 23, current_minutes: 26, extra_minutes: -3 }],
    change: { order: ['p2', 'p3', 'p1'] },
    status: 'expired',
    dismissReason: null,
    createdAt: iso(RUN_AT - 7 * DAY + 4 * 60 * 1000),
    decidedAt: iso(RUN_AT - 5 * DAY),
  },
];

/** 2시간 칸별 탐지 수 (목업). 주말 14–16시가 가장 많아요. */
const HOURLY = [0, 0, 0, 1, 3, 6, 9, 22, 12, 5, 1, 0];

const steps: AgentRunStep[] = [
  {
    seq: 1,
    stepType: 'collect',
    title: '최근 7일 기록을 모았어요',
    reason: null,
    tool: null,
    input: { days: 7 },
    output: { patrols: 14, detections: 59, skipped: 3, errors: 1, points: 3, schedules: 2 },
    createdAt: iso(RUN_AT),
  },
  {
    seq: 2,
    stepType: 'query',
    title: '시간대별 탐지를 묶어 봤어요',
    reason: '쓰레기가 많은 시간대를 찾으려고요',
    tool: 'get_detection_stats',
    input: { days: 7, group_by: 'hour' },
    output: {
      group_by: 'hour',
      days: 7,
      groups: HOURLY.map((detections, i) => {
        const h = i * 2;
        const pad = (n: number) => String(n).padStart(2, '0');
        return { key: `${pad(h)}–${pad(h + 2)}`, detections, collected: detections, failed: 0 };
      }),
    },
    createdAt: iso(RUN_AT + 30 * 1000),
  },
  {
    seq: 3,
    stepType: 'query',
    title: '지점별 탐지를 묶어 봤어요',
    reason: '순서를 바꿀 만한 지점을 찾으려고요',
    tool: 'get_detection_stats',
    input: { days: 7, group_by: 'point' },
    output: {
      group_by: 'point',
      days: 7,
      groups: [
        { key: '잔디광장', point_id: 'p1', detections: 25, collected: 22, failed: 3 },
        { key: '공연장 앞', point_id: 'p2', detections: 11, collected: 10, failed: 1 },
        { key: '벤치 쉼터', point_id: 'p3', detections: 14, collected: 14, failed: 0 },
        { key: '지점 밖', point_id: null, detections: 9, collected: 7, failed: 2 },
      ],
    },
    createdAt: iso(RUN_AT + 60 * 1000),
  },
  {
    seq: 4,
    stepType: 'query',
    title: '공연장 앞 기록을 봤어요',
    reason: '건너뛴 날이 많아서요',
    tool: 'get_point_detail',
    input: { point_id: 'p2', days: 7 },
    output: {
      point_id: 'p2',
      name: '공연장 앞',
      days: 7,
      by_day: [0, 1, 0, 1, 0, 1, 0].map((skipped, i) => ({
        date: new Date(RUN_AT - (7 - i) * DAY).toISOString().slice(0, 10),
        arrived: 2 - skipped,
        skipped,
        skip_reasons: skipped ? ['길이 막혀요'] : [],
        detections: 1 + (i % 3),
      })),
    },
    createdAt: iso(RUN_AT + 90 * 1000),
  },
];

export const mockProposalRuns: ProposalRun[] = [
  {
    id: 'run1',
    type: 'proposal',
    time: '09:00',
    startedAt: iso(RUN_AT),
    status: 'done',
    title: '제안 3개를 만들었어요',
    details: steps.map((step) => step.title),
    steps,
  },
  {
    id: 'run0',
    type: 'proposal',
    time: '09:00',
    startedAt: iso(RUN_AT - 7 * DAY),
    status: 'done',
    title: '제안 3개를 만들었어요',
    details: [],
    steps: [],
  },
];
