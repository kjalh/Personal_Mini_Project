// A-01 홈 - 지난 제안: 홈에서 고른 로봇이 받은 제안 중 처리한 것(적용 · 무시 · 만료)을 실행(주)별로 보여 줘요.
// 줄을 누르면 펼쳐서 요약과 근거를 보고, '근거 보기'로 제안 근거 화면을 열어요.
import type { NativeStackScreenProps } from '@react-navigation/native-stack';
import { useState } from 'react';
import { Pressable, ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import type { Proposal, ProposalStatus } from '@/api/types';
import { Badge, Card, FilterChip, Header, Text } from '@/components';
import { useProposals } from '@/hooks/useProposals';
import { usePullRefresh } from '@/hooks/usePullRefresh';
import { usePatrolRobots, useRouteConfig } from '@/hooks/useRoute';
import type { RootParams } from '@/navigation';
import { colors, layout, space } from '@/theme';
import type { PointNamer } from '@/utils/proposals';
import {
  decidedText,
  evidenceRow,
  formatMonthDayWeek,
  knownPointNames,
  pointNamer,
  proposalStatusBadge,
} from '@/utils/proposals';

import { EvidenceRows, KindChip } from './parts';

type Props = NativeStackScreenProps<RootParams, 'PastProposals'>;

type Filter = 'all' | Exclude<ProposalStatus, 'pending'>;

const FILTERS: { key: Filter; label: string }[] = [
  { key: 'all', label: '전체' },
  { key: 'applied', label: '적용' },
  { key: 'dismissed', label: '무시' },
  { key: 'expired', label: '만료' },
];

/** 같은 실행(주)에서 나온 제안끼리 묶어요. 목록이 최신순이라 묶음도 최신순이에요. */
function groupByRun(list: Proposal[]) {
  const groups: { runId: string; startedAt: string; items: Proposal[] }[] = [];
  list.forEach((p) => {
    const group = groups.find((g) => g.runId === p.runId);
    if (group) {
      group.items.push(p);
      if (p.createdAt < group.startedAt) group.startedAt = p.createdAt;
    } else groups.push({ runId: p.runId, startedAt: p.createdAt, items: [p] });
  });
  return groups;
}

export function PastProposalsScreen({ route, navigation }: Props) {
  const [robotId, setRobotId] = useState(route.params.robotId);
  const [filter, setFilter] = useState<Filter>('all');
  const [open, setOpen] = useState<string>();
  const { data: robots } = usePatrolRobots();
  const { data: proposals, error, reload, refresh } = useProposals(robotId, { limit: 100 });
  const { data: routeConfig } = useRouteConfig(robotId);
  const refreshControl = usePullRefresh(refresh);

  const decided = (proposals ?? []).filter((p) => p.status !== 'pending');
  const shown = decided.filter((p) => filter === 'all' || p.status === filter);
  const groups = groupByRun(shown);

  return (
    <SafeAreaView style={s.screen} edges={['top']}>
      <Header title="지난 제안" onBack={() => navigation.goBack()} />
      <ScrollView contentContainerStyle={s.content} refreshControl={refreshControl}>
        {/* 로봇이 여러 대면 칩으로 바꿔 볼 수 있어요 */}
        {robots && robots.length > 1 ? (
          <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={s.chips}>
            {robots.map((r) => (
              <FilterChip
                key={r.id}
                label={r.name}
                selected={r.id === robotId}
                onPress={() => {
                  setRobotId(r.id);
                  setOpen(undefined);
                }}
              />
            ))}
          </ScrollView>
        ) : null}

        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={s.chips}>
          {FILTERS.map((f) => (
            <FilterChip
              key={f.key}
              label={f.label}
              minWidth={64}
              selected={filter === f.key}
              onPress={() => setFilter(f.key)}
            />
          ))}
        </ScrollView>

        {error ? (
          <Text variant="13-regular" color="error">
            {error.message}
          </Text>
        ) : !proposals ? (
          <Text variant="13-regular" color="textSub">
            지난 제안을 불러오고 있어요…
          </Text>
        ) : !groups.length ? (
          <Card style={s.empty}>
            <Text variant="15-bold">{decided.length ? '이 상태의 제안이 없어요' : '아직 처리한 제안이 없어요'}</Text>
            <Text variant="13-regular" color="textSub" lineHeight="relaxed">
              적용하거나 무시한 제안, 경로가 바뀌어 만료된 제안이 여기에 쌓여요.
            </Text>
          </Card>
        ) : (
          groups.map((group) => (
            <View key={group.runId} style={s.group}>
              <Text variant="13-bold" color="textSub">
                {formatMonthDayWeek(group.startedAt)} 실행
              </Text>
              <Card style={s.groupCard}>
                {group.items.map((p, i) => (
                  <PastRow
                    key={p.id}
                    proposal={p}
                    first={i === 0}
                    open={open === p.id}
                    pointName={pointNamer(routeConfig?.points, knownPointNames(p))}
                    onToggle={() => setOpen((now) => (now === p.id ? undefined : p.id))}
                    onEvidence={() => navigation.navigate('ProposalEvidence', { robotId, proposalId: p.id })}
                  />
                ))}
              </Card>
            </View>
          ))
        )}
        {error ? (
          <Pressable onPress={reload} accessibilityRole="button" style={s.retry}>
            <Text variant="13-semibold" color="brandText">
              다시 불러오기
            </Text>
          </Pressable>
        ) : null}
      </ScrollView>
    </SafeAreaView>
  );
}

function PastRow({
  proposal,
  first,
  open,
  pointName,
  onToggle,
  onEvidence,
}: {
  proposal: Proposal;
  first: boolean;
  open: boolean;
  pointName: PointNamer;
  onToggle: () => void;
  onEvidence: () => void;
}) {
  const badge = proposalStatusBadge(proposal);
  return (
    <View style={[s.row, first ? null : s.rowLine]}>
      <Pressable
        onPress={onToggle}
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
        style={s.rowHead}
      >
        <View style={s.rowText}>
          <Text variant="14-bold">{proposal.title}</Text>
          <Text variant="12-regular" color="textSub" numberOfLines={open ? undefined : 1}>
            {decidedText(proposal)}
          </Text>
        </View>
        <Badge label={badge.label} tone={badge.tone} />
      </Pressable>
      {open ? (
        <View style={s.detail}>
          <KindChip kind={proposal.kind} />
          <Text variant="13-regular" lineHeight="relaxed">
            {proposal.summary}
          </Text>
          <EvidenceRows rows={proposal.evidence.map((item) => evidenceRow(item, pointName))} />
          <Pressable onPress={onEvidence} accessibilityRole="link" hitSlop={8} style={s.link}>
            <Text variant="13-semibold" color="brandText">
              근거 보기 ›
            </Text>
          </Pressable>
        </View>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  content: { padding: layout.screenPadding, gap: space[16] },
  chips: { gap: space[8] },
  empty: { gap: space[8] },
  group: { gap: space[8] },
  groupCard: { paddingVertical: space[4] },
  row: { paddingVertical: space[12], gap: space[12] },
  rowLine: { borderTopWidth: 1, borderTopColor: colors.border },
  rowHead: { flexDirection: 'row', alignItems: 'center', gap: space[12], minHeight: layout.touchMin },
  rowText: { flex: 1, gap: space[4] },
  detail: { gap: space[8], backgroundColor: colors.bg, borderRadius: 14, padding: space[12] },
  link: { alignSelf: 'flex-start' },
  retry: { alignSelf: 'center', minHeight: layout.touchMin, justifyContent: 'center' },
});
