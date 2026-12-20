// A-01 홈 - 제안 근거: 제안 한 개의 내용, 적용하면 바뀌는 것, 최근 7일 근거(그래프 · 근거 줄)를 보여 줘요.
// 제안 하나만 주는 API가 없어서 로봇 제안 목록(GET /robots/{id}/proposals)에서 찾고,
// 그래프는 제안을 만든 실행의 도구 결과(GET /logs/{runId})로 그려요.
import type { NativeStackScreenProps } from '@react-navigation/native-stack';
import { useState } from 'react';
import { ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import type { PatrolSlot, Proposal } from '@/api/types';
import { Badge, Button, Card, Header, Text } from '@/components';
import { useProposalRun, useProposals } from '@/hooks/useProposals';
import { usePullRefresh } from '@/hooks/usePullRefresh';
import { useRouteConfig } from '@/hooks/useRoute';
import type { RootParams } from '@/navigation';
import { colors, layout, radius, space } from '@/theme';
import type { PointNamer } from '@/utils/proposals';
import {
  applyLabel,
  decidedText,
  evidenceRow,
  formatMonthDay,
  knownPointNames,
  pointNamer,
  proposalChart,
  proposalStatusBadge,
  scheduleText,
} from '@/utils/proposals';
import { REPEAT_LABEL } from '@/utils/route';

import { DismissProposalSheet } from './DismissProposalSheet';
import { EvidenceRows, KindChip, ProposalChartView, useProposalDecision } from './parts';

type Props = NativeStackScreenProps<RootParams, 'ProposalEvidence'>;

export function ProposalEvidenceScreen({ route, navigation }: Props) {
  const { robotId, proposalId } = route.params;
  const { data: proposals, error, reload, refresh } = useProposals(robotId, { limit: 100 });
  const { data: routeConfig } = useRouteConfig(robotId);
  const proposal = proposals?.find((p) => p.id === proposalId);
  const { data: run } = useProposalRun(proposal?.runId);
  const refreshControl = usePullRefresh(refresh);
  const { busyId, error: sendError, notice, apply, dismiss } = useProposalDecision(reload);
  const [dismissing, setDismissing] = useState(false);

  if (!proposal) {
    return (
      <SafeAreaView style={s.screen} edges={['top']}>
        <Header title="제안 근거" onBack={() => navigation.goBack()} />
        <View style={s.content}>
          <Text variant="13-regular" color={error ? 'error' : 'textSub'}>
            {error?.message ?? (proposals ? '제안을 찾을 수 없어요' : '제안을 불러오고 있어요…')}
          </Text>
          {error ? <Button label="다시 불러오기" onPress={reload} /> : null}
        </View>
      </SafeAreaView>
    );
  }

  const pointName = pointNamer(routeConfig?.points, knownPointNames(proposal, run?.steps));
  const chart = proposalChart(proposal, run?.steps, pointName);
  const rows = proposal.evidence.map((item) => evidenceRow(item, pointName));
  const pending = proposal.status === 'pending';
  const busy = busyId === proposal.id;

  return (
    <SafeAreaView style={s.screen} edges={pending ? ['top', 'bottom'] : ['top']}>
      <Header title="제안 근거" onBack={() => navigation.goBack()} />
      <ScrollView contentContainerStyle={s.content} refreshControl={refreshControl}>
        <SummaryCard proposal={proposal} />

        {notice ? (
          <View style={[s.note, s.noteDone]}>
            <Text variant="13-semibold" color="textDone">
              {notice}
            </Text>
          </View>
        ) : null}
        {sendError ? (
          <View style={[s.note, s.noteError]}>
            <Text variant="13-semibold" color="error">
              {sendError.message}
            </Text>
          </View>
        ) : null}

        {proposal.kind !== 'check_point' ? (
          <ChangeBox
            proposal={proposal}
            schedule={routeConfig?.schedule}
            currentOrder={routeConfig?.points.map((point) => point.id)}
            pointName={pointName}
          />
        ) : null}

        <View style={s.section}>
          <Text variant="17-bold">근거 · 최근 7일 기록</Text>
          {chart ? (
            <Card>
              <ProposalChartView chart={chart} />
            </Card>
          ) : null}
          <Card style={s.rowsCard}>
            <EvidenceRows rows={rows} />
          </Card>
        </View>
      </ScrollView>

      {pending ? (
        <View style={s.bottom}>
          <View style={s.flex1}>
            <Button label="무시" variant="soft" disabled={!!busyId} onPress={() => setDismissing(true)} />
          </View>
          <View style={s.flex1}>
            <Button
              label={busy && !dismissing ? '보내는 중…' : applyLabel(proposal)}
              disabled={!!busyId}
              onPress={() => apply(proposal)}
            />
          </View>
        </View>
      ) : null}

      <DismissProposalSheet
        proposal={dismissing ? proposal : null}
        sending={busy}
        onClose={() => setDismissing(false)}
        onDismiss={async (reason) => {
          await dismiss(proposal, reason);
          setDismissing(false);
        }}
      />
    </SafeAreaView>
  );
}

/** 제안 요약: 종류 · 날짜 · (처리했으면 상태) · 제목 · 요약 · 이유 */
function SummaryCard({ proposal }: { proposal: Proposal }) {
  const badge = proposalStatusBadge(proposal);
  return (
    <Card style={s.summary}>
      <View style={s.metaRow}>
        <KindChip kind={proposal.kind} />
        <Text variant="11-regular" color="textSub" style={s.flex1}>
          {formatMonthDay(proposal.createdAt)} 제안
        </Text>
        {proposal.status !== 'pending' ? <Badge label={badge.label} tone={badge.tone} /> : null}
      </View>
      <Text variant="18-bold">{proposal.title}</Text>
      <Text variant="14-regular" lineHeight="relaxed">
        {proposal.summary}
      </Text>
      <Text variant="13-regular" color="textSub" lineHeight="loose">
        {proposal.reason}
      </Text>
      {proposal.status !== 'pending' ? (
        <Text variant="12-regular" color="textSub">
          {decidedText(proposal)}
        </Text>
      ) : null}
    </Card>
  );
}

/**
 * 적용하면 바뀌는 것: 시간표 추가는 시간표 칩, 순서 바꾸기는 지금 순서와 바꾼 순서.
 * 앱은 제안을 만든 때의 경로를 따로 받지 않아서 '지금'은 지금 저장된 경로 · 시간표예요.
 */
function ChangeBox({
  proposal,
  schedule,
  currentOrder,
  pointName,
}: {
  proposal: Proposal;
  schedule: PatrolSlot[] | undefined;
  currentOrder: string[] | undefined;
  pointName: PointNamer;
}) {
  const applied = proposal.status === 'applied';
  const pending = proposal.status === 'pending';
  if (proposal.kind === 'add_schedule') {
    const slots = (schedule ?? []).filter((slot) => slot.on);
    const added = scheduleText(proposal.change.run_at, proposal.change.repeat);
    return (
      <View style={s.changeBox}>
        <Text variant="14-bold">
          {applied ? '시간표에 이 순찰을 더했어요' : pending ? '적용하면 시간표가 이렇게 바뀌어요' : '제안한 시간표'}
        </Text>
        <View style={s.slotWrap}>
          {applied
            ? null
            : slots.map((slot) => (
                <View key={slot.id} style={s.slot}>
                  <Text variant="12-semibold" color="textSub">
                    {REPEAT_LABEL[slot.repeat]} {slot.time}
                  </Text>
                </View>
              ))}
          <View style={[s.slot, s.slotNew]}>
            <Text variant="12-bold" color="card">
              + {added}
            </Text>
          </View>
        </View>
        {!applied && !slots.length ? (
          <Text variant="12-regular" color="textSub">
            지금 켜 둔 순찰 시간이 없어요
          </Text>
        ) : null}
      </View>
    );
  }

  if (proposal.kind === 'reorder_points') {
    const next = proposal.change.order.map(String);
    const now = currentOrder ?? [];
    return (
      <View style={s.changeBox}>
        <Text variant="14-bold">
          {applied ? '순찰 순서를 이렇게 바꿨어요' : pending ? '적용하면 순찰 순서가 이렇게 바뀌어요' : '제안한 순서'}
        </Text>
        <View style={s.orderRow}>
          {applied || !now.length ? null : (
            <OrderList title="지금 순서" ids={now} pointName={pointName} compare={next} />
          )}
          <OrderList title="바꾼 순서" ids={next} pointName={pointName} compare={now} highlight />
        </View>
      </View>
    );
  }
  return null;
}

function OrderList({
  title,
  ids,
  pointName,
  compare,
  highlight,
}: {
  title: string;
  ids: string[];
  pointName: PointNamer;
  compare: string[];
  highlight?: boolean;
}) {
  return (
    <View style={[s.orderCol, highlight ? s.orderColOn : null]}>
      <Text variant="12-bold" color={highlight ? 'brandText' : 'textSub'}>
        {title}
      </Text>
      {ids.map((id, i) => {
        const moved = compare.length > 0 && compare[i] !== id;
        return (
          <View key={id} style={s.orderItem}>
            <Text variant="12-bold" color={highlight && moved ? 'brandText' : 'textSub'} style={s.orderNo}>
              {i + 1}
            </Text>
            <Text
              variant={highlight && moved ? '13-bold' : '13-regular'}
              color={highlight && moved ? 'brandText' : 'text'}
              style={s.flex1}
              numberOfLines={1}
            >
              {pointName(id)}
            </Text>
          </View>
        );
      })}
    </View>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  flex1: { flex: 1 },
  content: { padding: layout.screenPadding, gap: space[16], paddingBottom: space[32] },
  section: { gap: space[12] },
  summary: { gap: space[8] },
  metaRow: { flexDirection: 'row', alignItems: 'center', gap: space[8] },
  note: { borderRadius: 14, padding: space[12] },
  noteDone: { backgroundColor: colors.bgDone },
  noteError: { backgroundColor: colors.bgError },
  changeBox: {
    backgroundColor: colors.bgBrandSoft,
    borderRadius: radius[16],
    padding: space[16],
    gap: space[12],
  },
  slotWrap: { flexDirection: 'row', flexWrap: 'wrap', gap: space[8] },
  slot: {
    borderRadius: radius.pill,
    backgroundColor: colors.card,
    paddingHorizontal: space[12],
    paddingVertical: 6,
  },
  slotNew: { backgroundColor: colors.brand },
  orderRow: { flexDirection: 'row', gap: space[8] },
  orderCol: { flex: 1, backgroundColor: colors.card, borderRadius: 14, padding: space[12], gap: space[8] },
  orderColOn: { borderWidth: 1.5, borderColor: colors.brand },
  orderItem: { flexDirection: 'row', alignItems: 'center', gap: space[8] },
  orderNo: { width: 16, textAlign: 'center' },
  rowsCard: { paddingVertical: space[4] },
  bottom: {
    flexDirection: 'row',
    gap: space[8],
    paddingHorizontal: layout.screenPadding,
    paddingTop: space[12],
    paddingBottom: space[12],
    backgroundColor: colors.card,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
});
