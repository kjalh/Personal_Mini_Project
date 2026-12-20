// 운영 개선 제안 화면들(A-01 홈 · 제안 근거 · 지난 제안)이 같이 쓰는 부품이에요.
import { useCallback, useState } from 'react';
import { StyleSheet, View } from 'react-native';

import { ApiError } from '@/api/client';
import { applyProposal, dismissProposal } from '@/api/proposals';
import type { Proposal } from '@/api/types';
import { Text } from '@/components';
import { colors, radius, space } from '@/theme';
import { PROPOSAL_KIND_LABEL } from '@/utils/labels';
import type { ChartBar, EvidenceRow, ProposalChart } from '@/utils/proposals';
import { scheduleText } from '@/utils/proposals';

/** 제안 종류 칩 (시간표 추가 · 순서 바꾸기 · 지점 확인) */
export function KindChip({ kind }: { kind: Proposal['kind'] }) {
  return (
    <View style={s.chip}>
      <Text variant="11-semibold" color="brandText">
        {PROPOSAL_KIND_LABEL[kind]}
      </Text>
    </View>
  );
}

/** 근거 줄 목록: 항목 · 값 · 설명 */
export function EvidenceRows({ rows }: { rows: EvidenceRow[] }) {
  return (
    <View style={s.rows}>
      {rows.map((row, i) => (
        <View key={i} style={[s.row, i > 0 ? s.rowLine : null]}>
          <View style={s.rowTop}>
            <Text variant="13-semibold" style={s.rowLabel}>
              {row.label}
            </Text>
            {row.value ? (
              <Text variant="13-bold" color="brandText" style={s.rowValue}>
                {row.value}
              </Text>
            ) : null}
          </View>
          {row.note ? (
            <Text variant="12-regular" color="textSub" lineHeight="relaxed">
              {row.note}
            </Text>
          ) : null}
        </View>
      ))}
    </View>
  );
}

const CHART_HEIGHT = 96;

/** 근거 막대 그래프. 제안과 이어진 막대(예: 새 순찰 시간대)는 진한 색으로 보여 줘요. */
export function ProposalChartView({ chart }: { chart: ProposalChart }) {
  const max = Math.max(...chart.bars.map((b) => b.value), 1);
  return (
    <View style={s.chart}>
      <View style={s.chartHead}>
        <Text variant="13-bold">{chart.title}</Text>
        <Text variant="11-regular" color="textSub">
          {chart.caption}
        </Text>
      </View>
      <View style={s.bars} accessibilityLabel={describeBars(chart.bars, chart.unit)}>
        {chart.bars.map((bar) => (
          <View key={bar.key} style={s.barCol}>
            <Text variant="10-semibold" color={bar.highlight ? 'brandText' : 'textSub'}>
              {bar.value > 0 ? bar.value : ''}
            </Text>
            <View
              style={[
                s.bar,
                {
                  height: Math.max(2, Math.round((bar.value / max) * CHART_HEIGHT)),
                  backgroundColor: bar.highlight ? colors.brand : colors.bgSelected,
                },
              ]}
            />
            <Text
              variant={bar.highlight ? '10-bold' : '10-regular'}
              color={bar.highlight ? 'brandText' : 'textSub'}
              numberOfLines={1}
            >
              {bar.label}
            </Text>
          </View>
        ))}
      </View>
    </View>
  );
}

const describeBars = (bars: ChartBar[], unit: string) => bars.map((b) => `${b.label} ${b.value}${unit}`).join(', ');

/** 적용 · 무시가 끝났을 때 보여 줄 한 줄 */
function doneMessage(p: Proposal) {
  if (p.status === 'dismissed') return "제안을 무시했어요. '지난 제안'에서 다시 볼 수 있어요";
  if (p.kind === 'add_schedule') return `시간표에 ${scheduleText(p.change.run_at, p.change.repeat)} 순찰을 더했어요`;
  if (p.kind === 'reorder_points') return '순찰 순서를 바꿨어요. 다음 순찰부터 이 순서로 돌아요';
  return '현장을 확인하기로 남겼어요. 경로와 시간표는 그대로예요';
}

/**
 * 적용 · 무시 보내기. 끝나면(실패해도 409면 상태가 바뀌었으니) onChanged로 목록을 다시 불러요.
 * busyId: 보내는 중인 제안, error: 실패한 제안과 서버 메시지 (예: 경로가 바뀌어서 이 제안은 쓸 수 없어요)
 */
export function useProposalDecision(onChanged: () => void) {
  const [busyId, setBusyId] = useState<string>();
  const [error, setError] = useState<{ id: string; message: string }>();
  const [notice, setNotice] = useState<string>();

  const send = useCallback(
    async (id: string, action: () => Promise<Proposal>) => {
      setBusyId(id);
      setError(undefined);
      setNotice(undefined);
      try {
        setNotice(doneMessage(await action()));
        onChanged();
        return true;
      } catch (e) {
        setError({ id, message: e instanceof Error ? e.message : '보내지 못했어요. 다시 시도해 주세요' });
        if (e instanceof ApiError && e.status === 409) onChanged();
        return false;
      } finally {
        setBusyId(undefined);
      }
    },
    [onChanged],
  );

  const apply = useCallback((p: Proposal) => send(p.id, () => applyProposal(p.id)), [send]);
  const dismiss = useCallback(
    (p: Proposal, reason?: string) => send(p.id, () => dismissProposal(p.id, reason)),
    [send],
  );
  return { busyId, error, notice, apply, dismiss };
}

const s = StyleSheet.create({
  chip: {
    alignSelf: 'flex-start',
    backgroundColor: colors.bgBrandSoft,
    borderRadius: radius.pill,
    paddingHorizontal: space[8],
    paddingVertical: 3,
  },
  rows: { gap: 0 },
  row: { paddingVertical: space[12], gap: space[4] },
  rowLine: { borderTopWidth: 1, borderTopColor: colors.border },
  rowTop: { flexDirection: 'row', alignItems: 'flex-start', gap: space[8] },
  rowLabel: { flex: 1 },
  rowValue: { flexShrink: 1, textAlign: 'right' },
  chart: { gap: space[12] },
  chartHead: { flexDirection: 'row', alignItems: 'baseline', justifyContent: 'space-between', gap: space[8] },
  bars: { flexDirection: 'row', alignItems: 'flex-end', gap: space[4] },
  barCol: { flex: 1, alignItems: 'center', gap: space[4] },
  bar: { alignSelf: 'stretch', borderRadius: 4 },
});
