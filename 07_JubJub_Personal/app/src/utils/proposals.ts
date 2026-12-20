// 운영 개선 제안을 화면 글자로 바꿔요: 상태 배지, 근거 줄(항목 · 값 · 설명), 근거 그래프 막대.
// 근거(evidence)는 에이전트가 도구 결과에서 골라 적은 그대로라 키가 정해져 있지 않아요.
// 아는 키는 한국어로 바꾸고, 모르는 키는 숫자만 조용히 붙여서 없는 근거를 지어내지 않게 해요.
import type {
  AgentRunStep,
  PatrolPoint,
  Proposal,
  ProposalEvidence,
  ProposalPointId,
  ScheduleRepeat,
} from '@/api/types';
import type { Tone } from '@/theme';

import { REPEAT_LABEL } from './route';

const DAYS = ['일', '월', '화', '수', '목', '금', '토'];

/** '12월 8일' */
export function formatMonthDay(iso: string) {
  const d = new Date(iso);
  return `${d.getMonth() + 1}월 ${d.getDate()}일`;
}

/** '12월 8일 (월)' */
export function formatMonthDayWeek(iso: string) {
  const d = new Date(iso);
  return `${formatMonthDay(iso)} (${DAYS[d.getDay()]})`;
}

/** 지점 ID → 이름. 지금 경로 → 에이전트가 본 이름 순서로 찾고, 없으면 '지점 15'처럼 보여 줘요. */
export type PointNamer = (id: ProposalPointId) => string;

export function pointNamer(points: PatrolPoint[] | undefined, known?: Map<string, string>): PointNamer {
  return (id) => points?.find((p) => p.id === String(id))?.name ?? known?.get(String(id)) ?? `지점 ${id}`;
}

const isPointId = (v: unknown): v is ProposalPointId =>
  (typeof v === 'number' && Number.isFinite(v)) || (typeof v === 'string' && v !== '');

/**
 * 에이전트가 근거 · 도구 결과에서 본 지점 이름 (지점 ID → 이름).
 * 그사이 경로에서 빠진 지점도 이름으로 보여 줄 수 있어요.
 */
export function knownPointNames(proposal: Pick<Proposal, 'evidence'>, steps?: AgentRunStep[]) {
  const names = new Map<string, string>();
  const add = (id: unknown, name: unknown) => {
    if (isPointId(id) && typeof name === 'string' && name) names.set(String(id), name);
  };
  steps?.forEach(({ output }) => {
    add(output.point_id, output.name);
    if (output.group_by === 'point' && Array.isArray(output.groups))
      (output.groups as { point_id?: unknown; key?: unknown }[]).forEach((g) => add(g.point_id, g.key));
  });
  proposal.evidence.forEach((e) => add(e.point_id, e.name));
  return names;
}

/** 시간표 추가 제안의 '주말 14:00' */
export function scheduleText(runAt: string, repeat: ScheduleRepeat) {
  return `${REPEAT_LABEL[repeat] ?? ''} ${runAt}`.trim();
}

/** 상태 배지 글자 · 색. 지점 확인은 적용 대신 '확인함'이에요. */
export function proposalStatusBadge(p: Pick<Proposal, 'kind' | 'status'>): { label: string; tone: Tone } {
  switch (p.status) {
    case 'applied':
      return { label: p.kind === 'check_point' ? '확인함' : '적용함', tone: 'done' };
    case 'dismissed':
      return { label: '무시함', tone: 'neutral' };
    case 'expired':
      return { label: '만료', tone: 'warn' };
    default:
      return { label: '답을 기다려요', tone: 'brand' };
  }
}

/** 처리한 제안의 한 줄. 예) 12월 9일에 무시했어요 · 그 시간엔 사람이 많아요 */
export function decidedText(p: Proposal) {
  const when = p.decidedAt ? `${formatMonthDay(p.decidedAt)}에 ` : '';
  if (p.status === 'applied') return `${when}${p.kind === 'check_point' ? '확인하기로 했어요' : '적용했어요'}`;
  if (p.status === 'dismissed') return `${when}무시했어요${p.dismissReason ? ` · ${p.dismissReason}` : ''}`;
  if (p.status === 'expired') return `${when}경로나 시간표가 바뀌어서 쓸 수 없게 됐어요`;
  return '';
}

/** 적용 버튼 글자. 지점 확인은 경로를 바꾸지 않아서 '확인할게요'예요. */
export const applyLabel = (p: Pick<Proposal, 'kind'>) => (p.kind === 'check_point' ? '확인할게요' : '적용하기');

// ---------- 근거 줄 ----------

export type EvidenceRow = { label: string; value: string; note: string };

const TOOL_LABEL: Record<string, string> = {
  get_point_detail: '지점 기록',
  get_detection_stats: '탐지 묶어 보기',
  get_past_proposals: '지난 제안',
  estimate_patrol: '순찰 시간 어림',
  check_schedule_conflicts: '시간표 겹침 확인',
};

/** tool이 "basics"일 때 key마다 이름 (에이전트가 처음 받는 최근 7일 기본 자료) */
const BASICS_LABEL: Record<string, string> = {
  hourly: '시간대별 탐지',
  point_stats: '지점별 기록',
  patrol_results: '순찰 결과',
  schedules: '시간표',
  errors: '로봇 오류',
};

const signedMinutes = (n: number) => (n < 0 ? `${-n}분 짧아요` : n > 0 ? `${n}분 길어요` : '같아요');

/** 아는 숫자 키 → 값 글자 (이 순서대로 붙여요) */
const VALUE_FIELDS: [string, (n: number) => string][] = [
  ['weekend', (n) => `주말 ${n}개`],
  ['weekday', (n) => `평일 ${n}개`],
  ['detections', (n) => `탐지 ${n}개`],
  ['collected', (n) => `수거 ${n}개`],
  ['failed', (n) => `줍기 실패 ${n}개`],
  ['arrived', (n) => `도착 ${n}번`],
  ['skipped', (n) => `건너뜀 ${n}번`],
  ['completed', (n) => `끝까지 돈 순찰 ${n}번`],
  ['aborted', (n) => `중단 ${n}번`],
  ['stopped', (n) => `멈춤 ${n}번`],
  ['missed', (n) => `시작 못 함 ${n}번`],
  ['count', (n) => `${n}번`],
  ['minutes', (n) => `${n}분`],
  ['current_minutes', (n) => `지금 ${n}분`],
  ['extra_minutes', signedMinutes],
  ['median_minutes', (n) => `보통 ${n}분`],
  ['patrol_minutes', (n) => `순찰 한 번 ${n}분`],
  ['gap_minutes', (n) => `${n}분 차이`],
  ['distance_m', (n) => `${n}m`],
];

/** 항목 · 값을 만드는 데 쓴 키 (설명 글에 다시 넣지 않아요) */
const SUBJECT_KEYS = new Set([
  'tool',
  'key',
  'group_by',
  'point_id',
  'name',
  'range',
  'run_at',
  'repeat',
  'date',
  'days',
]);

const isNumber = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

function subjectOf(item: ProposalEvidence, pointName: PointNamer): string | null {
  const { point_id: pointId, name, run_at: runAt, repeat, range, date } = item;
  if (isNumber(pointId) || typeof pointId === 'string') return typeof name === 'string' ? name : pointName(pointId);
  if (typeof name === 'string') return name;
  if (typeof runAt === 'string')
    return typeof repeat === 'string' && repeat in REPEAT_LABEL ? scheduleText(runAt, repeat as ScheduleRepeat) : runAt;
  if (typeof range === 'string') return `${range}시`;
  if (typeof date === 'string') return formatMonthDay(date);
  // 기본 자료가 아닌 도구의 key는 묶음 이름이에요 (예: 요일 '토', 재질 'can')
  if (item.tool !== 'basics' && typeof item.key === 'string') return item.key;
  return null;
}

function valuesOf(item: ProposalEvidence): string[] {
  const values = VALUE_FIELDS.filter(([key]) => isNumber(item[key])).map(([key, format]) =>
    format(item[key] as number),
  );
  // estimate_patrol 결과를 그대로 옮기면 지금 경로 시간이 current 안에 있어요
  const current = item.current as { minutes?: unknown } | undefined;
  if (current && isNumber(current.minutes) && !isNumber(item.current_minutes)) values.push(`지금 ${current.minutes}분`);
  if (typeof item.ok === 'boolean') values.push(item.ok ? '겹치는 시간표 없음' : '겹치는 시간표 있음');
  if (Array.isArray(item.conflicts) && item.conflicts.length) values.push(`겹침 ${item.conflicts.length}개`);
  if (!values.length) {
    // 아는 키가 없으면 숫자만이라도 보여 줘요 (키 이름은 그대로)
    Object.entries(item)
      .filter(([key, v]) => !SUBJECT_KEYS.has(key) && isNumber(v))
      .forEach(([key, v]) => values.push(`${key} ${v}`));
  }
  return values;
}

function notesOf(item: ProposalEvidence): string[] {
  const texts = new Set<string>();
  Object.entries(item).forEach(([key, v]) => {
    if (SUBJECT_KEYS.has(key)) return;
    if (typeof v === 'string' && v.trim()) texts.add(v.trim());
    if (Array.isArray(v)) v.forEach((x) => typeof x === 'string' && x.trim() && texts.add(x.trim()));
  });
  return [...texts];
}

/** 근거 한 개 → { 항목, 값, 설명 }. 예) { 공연장 앞, 건너뜀 3번, 지점 기록 · 길이 막혀요 } */
export function evidenceRow(item: ProposalEvidence, pointName: PointNamer): EvidenceRow {
  const source =
    item.tool === 'basics' ? (BASICS_LABEL[item.key ?? ''] ?? '기본 자료') : (TOOL_LABEL[item.tool] ?? item.tool);
  const subject = subjectOf(item, pointName);
  return {
    label: subject ?? source,
    value: valuesOf(item).join(' · '),
    note: [subject ? source : null, ...notesOf(item)].filter(Boolean).join(' · '),
  };
}

// ---------- 근거 그래프 ----------

export type ChartBar = { key: string; label: string; value: number; highlight: boolean };
export type ProposalChart = { title: string; caption: string; unit: string; bars: ChartBar[] };

type Group = { key?: unknown; point_id?: unknown; detections?: unknown };

/** 실행 단계 중 이 도구 결과 (같은 도구를 여러 번 불렀으면 마지막 것) */
function toolOutput(steps: AgentRunStep[] | undefined, tool: string, match: (out: Record<string, unknown>) => boolean) {
  return [...(steps ?? [])].reverse().find((step) => step.tool === tool && !step.output.error && match(step.output))
    ?.output;
}

/** '14:00' → '14–16' (2시간 칸) */
function hourRange(runAt: string) {
  const h = Math.floor(Number(runAt.slice(0, 2)) / 2) * 2;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(h)}–${pad(h + 2)}`;
}

/**
 * 근거 화면 그래프. 에이전트가 실제로 부른 도구 결과(GET /logs/{runId} 단계)에서 만들고,
 * 없으면 근거 안의 숫자로 만들어요. 막대가 2개보다 적으면 그래프 없이 근거 줄만 보여 줘요.
 */
export function proposalChart(
  proposal: Proposal,
  steps: AgentRunStep[] | undefined,
  pointName: PointNamer,
): ProposalChart | null {
  const chart = buildChart(proposal, steps, pointName);
  return chart && chart.bars.length >= 2 && chart.bars.some((b) => b.value > 0) ? chart : null;
}

function buildChart(proposal: Proposal, steps: AgentRunStep[] | undefined, pointName: PointNamer) {
  if (proposal.kind === 'add_schedule') {
    const target = hourRange(proposal.change.run_at);
    const out = toolOutput(steps, 'get_detection_stats', (o) => o.group_by === 'hour' && Array.isArray(o.groups));
    if (out) {
      const bars = (out.groups as Group[])
        .filter((g) => typeof g.key === 'string' && isNumber(g.detections))
        .map((g) => ({
          key: g.key as string,
          label: (g.key as string).slice(0, 2),
          value: g.detections as number,
          highlight: g.key === target,
        }));
      return { title: '시간대별 탐지', caption: `최근 ${out.days ?? 7}일 · 2시간 단위 · 시`, unit: '개', bars };
    }
    // 단계가 없으면 근거의 시간대 숫자로 그려요 (주말 시간표면 주말 수, 평일이면 평일 수)
    const field = proposal.change.repeat === 'weekends' ? 'weekend' : 'weekday';
    const bars = proposal.evidence
      .filter((e) => typeof e.range === 'string' && isNumber(e[field]))
      .map((e) => ({
        key: e.range as string,
        label: (e.range as string).slice(0, 2),
        value: e[field] as number,
        highlight: e.range === target,
      }));
    return {
      title: `${REPEAT_LABEL[proposal.change.repeat]} 시간대별 탐지`,
      caption: '최근 7일 · 시',
      unit: '개',
      bars,
    };
  }

  if (proposal.kind === 'reorder_points') {
    const order = proposal.change.order.map(String);
    const first = order[0];
    const out = toolOutput(steps, 'get_detection_stats', (o) => o.group_by === 'point' && Array.isArray(o.groups));
    const groups: Group[] = out
      ? (out.groups as Group[])
      : proposal.evidence.filter((e) => e.point_id != null && isNumber(e.detections));
    const byPoint = new Map(
      groups
        .filter((g) => (isNumber(g.point_id) || typeof g.point_id === 'string') && isNumber(g.detections))
        .map((g) => [String(g.point_id), g.detections as number]),
    );
    const bars = order
      .filter((id) => byPoint.has(id))
      .map((id) => ({ key: id, label: pointName(id), value: byPoint.get(id) ?? 0, highlight: id === first }));
    return { title: '지점별 탐지', caption: `최근 ${out?.days ?? 7}일 · 바꾼 순서대로`, unit: '개', bars };
  }

  const pointId = String(proposal.change.point_id);
  const out = toolOutput(steps, 'get_point_detail', (o) => String(o.point_id) === pointId && Array.isArray(o.by_day));
  if (!out) return null;
  const bars = (out.by_day as { date?: unknown; skipped?: unknown }[])
    .filter((d) => typeof d.date === 'string' && isNumber(d.skipped))
    .map((d) => {
      const [, m, day] = (d.date as string).split('-').map(Number);
      return {
        key: d.date as string,
        label: `${m}/${day}`,
        value: d.skipped as number,
        highlight: (d.skipped as number) > 0,
      };
    });
  return { title: '날짜별 건너뜀', caption: `최근 ${out.days ?? 7}일`, unit: '번', bars };
}
