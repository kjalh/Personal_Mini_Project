// A-01 홈 - 이번 주 제안: 에이전트가 매주 지난 7일 기록을 보고 낸 운영 개선 제안 (API 명세서 9-4 ~ 9-7).
// 카드는 짧게(종류 · 날짜 · 제목 · 요약)만 보여 주고, 자세한 근거는 '근거 보기'로 새 화면에서 봐요.
import { useFocusEffect } from '@react-navigation/native';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import { generateProposals } from '@/api/proposals';
import type { Proposal, ProposalRun } from '@/api/types';
import { Button, Card, SectionHeader, Text } from '@/components';
import { useLatestProposalRun, useProposals } from '@/hooks/useProposals';
import { DismissProposalSheet } from '@/screens/proposals/DismissProposalSheet';
import { KindChip, useProposalDecision } from '@/screens/proposals/parts';
import { colors, space } from '@/theme';
import { applyLabel, formatMonthDay, formatMonthDayWeek } from '@/utils/proposals';

// 제안 받기를 누른 뒤 이만큼 기다렸다가 다시 불러와요 (에이전트가 보통 1분 안에 끝나요)
const RELOAD_AFTER_GENERATE_MS = 30_000;

type Props = {
  robotId: string;
  robotName: string;
  /** 홈을 당겨서 새로고침할 때마다 바뀌어요 */
  refreshToken: number;
  onOpenEvidence: (proposal: Proposal) => void;
  onOpenPast: () => void;
};

export function ProposalSection({ robotId, robotName, refreshToken, onOpenEvidence, onOpenPast }: Props) {
  const { data: proposals, error, reload } = useProposals(robotId, { status: 'pending' });
  const { data: latestRun, reload: reloadRun } = useLatestProposalRun();
  const { busyId, error: sendError, notice, apply, dismiss } = useProposalDecision(reload);
  const [dismissing, setDismissing] = useState<Proposal | null>(null);

  useEffect(() => {
    if (refreshToken === 0) return;
    reload();
    reloadRun();
  }, [refreshToken, reload, reloadRun]);

  // 제안 근거 · 지난 제안 화면에서 적용 · 무시하고 돌아오면 다시 불러와요 (처음 그릴 때는 건너뛰어요)
  const firstFocus = useRef(true);
  useFocusEffect(
    useCallback(() => {
      if (firstFocus.current) {
        firstFocus.current = false;
        return;
      }
      reload();
    }, [reload]),
  );

  const count = proposals?.length ?? 0;

  return (
    <View style={s.section}>
      <SectionHeader title="이번 주 제안" action="지난 제안 ›" onPress={onOpenPast} />
      {count > 0 ? (
        <Text variant="12-regular" color="textSub">
          에이전트가 {robotName}의 지난 7일을 보고 제안했어요 · 답할 제안 {count}개
        </Text>
      ) : null}

      {notice ? (
        <View style={s.notice}>
          <Text variant="12-semibold" color="textDone">
            {notice}
          </Text>
        </View>
      ) : null}

      {error && !proposals ? (
        <Card style={s.card}>
          <Text variant="13-regular" color="error">
            {error.message}
          </Text>
          <Button label="제안 다시 불러오기" variant="soft" size="small" onPress={reload} />
        </Card>
      ) : !proposals ? (
        <Text variant="13-regular" color="textSub">
          제안을 불러오고 있어요…
        </Text>
      ) : count === 0 ? (
        <EmptyCard
          robotId={robotId}
          latestRun={latestRun ?? null}
          onStarted={() => {
            reload();
            reloadRun();
          }}
        />
      ) : (
        proposals.map((p) => (
          <ProposalCard
            key={p.id}
            proposal={p}
            busy={busyId === p.id}
            disabled={!!busyId}
            error={sendError?.id === p.id ? sendError.message : undefined}
            onEvidence={() => onOpenEvidence(p)}
            onApply={() => apply(p)}
            onDismiss={() => setDismissing(p)}
          />
        ))
      )}

      <DismissProposalSheet
        proposal={dismissing}
        sending={!!dismissing && busyId === dismissing.id}
        onClose={() => setDismissing(null)}
        onDismiss={async (reason) => {
          if (!dismissing) return;
          await dismiss(dismissing, reason);
          setDismissing(null);
        }}
      />
    </View>
  );
}

type CardProps = {
  proposal: Proposal;
  busy: boolean;
  disabled: boolean;
  error?: string;
  onEvidence: () => void;
  onApply: () => void;
  onDismiss: () => void;
};

/** 홈 제안 카드: 종류 · 날짜 · 제목 · 요약 · 근거 보기 · [무시] [적용하기] */
function ProposalCard({ proposal, busy, disabled, error, onEvidence, onApply, onDismiss }: CardProps) {
  return (
    <Card style={s.card} shadow>
      <View style={s.cardTop}>
        <KindChip kind={proposal.kind} />
        <Text variant="11-regular" color="textSub">
          {formatMonthDay(proposal.createdAt)}
        </Text>
      </View>
      <View style={s.cardText}>
        <Text variant="15-bold">{proposal.title}</Text>
        <Text variant="13-regular" color="textSub" lineHeight="relaxed">
          {proposal.summary}
        </Text>
      </View>
      <Pressable style={s.link} onPress={onEvidence} accessibilityRole="link" hitSlop={8}>
        <Text variant="13-semibold" color="brandText">
          근거 보기 ›
        </Text>
      </Pressable>
      {error ? (
        <Text variant="12-regular" color="error">
          {error}
        </Text>
      ) : null}
      <View style={s.actions}>
        <View style={s.flex1}>
          <Button label="무시" variant="soft" size="small" disabled={disabled} onPress={onDismiss} />
        </View>
        <View style={s.flex1}>
          <Button
            label={busy ? '보내는 중…' : applyLabel(proposal)}
            size="small"
            disabled={disabled}
            onPress={onApply}
          />
        </View>
      </View>
    </Card>
  );
}

/** 대기 중인 제안이 없을 때: 숨기지 않고 마지막 실행 결과와 '지금 제안 받기'를 보여 줘요 */
function EmptyCard({
  robotId,
  latestRun,
  onStarted,
}: {
  robotId: string;
  latestRun: ProposalRun | null;
  onStarted: () => void;
}) {
  const [sending, setSending] = useState(false);
  const [message, setMessage] = useState<{ text: string; error: boolean }>();
  const [waiting, setWaiting] = useState(false);

  // 실행을 시작했으면 잠시 뒤 한 번 다시 불러와요
  useEffect(() => {
    if (!waiting) return;
    const timer = setTimeout(() => {
      setWaiting(false);
      onStarted();
    }, RELOAD_AFTER_GENERATE_MS);
    return () => clearTimeout(timer);
  }, [waiting, onStarted]);

  const start = async () => {
    setSending(true);
    setMessage(undefined);
    try {
      await generateProposals(robotId);
      setMessage({ text: '에이전트가 기록을 살펴보고 있어요. 잠시 뒤 여기에 보여 드릴게요', error: false });
      setWaiting(true);
    } catch (e) {
      setMessage({ text: e instanceof Error ? e.message : '제안을 받지 못했어요', error: true });
    } finally {
      setSending(false);
    }
  };

  return (
    <Card style={s.card}>
      <Text variant="15-bold">이번 주는 바꿀 게 없어요</Text>
      <Text variant="13-regular" color="textSub" lineHeight="relaxed">
        {runText(latestRun)}
      </Text>
      {message ? (
        <Text variant="12-regular" color={message.error ? 'error' : 'brandText'}>
          {message.text}
        </Text>
      ) : null}
      <Button
        label={sending ? '보내는 중…' : '지금 제안 받기'}
        variant="soft"
        size="small"
        disabled={sending || waiting || latestRun?.status === 'running'}
        onPress={start}
      />
    </Card>
  );
}

function runText(run: ProposalRun | null) {
  const weekly = '에이전트가 매주 한 번 지난 7일 기록을 보고 제안해요.';
  if (!run) return weekly;
  if (run.status === 'running') return '에이전트가 지금 기록을 살펴보고 있어요.';
  const when = `${formatMonthDayWeek(run.startedAt)} ${run.time}`;
  if (run.status === 'failed') return `${when} 실행이 끝까지 되지 않았어요. 지금 다시 받아 볼 수 있어요.`;
  return `${when} 실행 · ${run.title}\n${weekly}`;
}

const s = StyleSheet.create({
  section: { gap: space[12] },
  card: { gap: space[12] },
  cardTop: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  cardText: { gap: space[4] },
  link: { alignSelf: 'flex-start' },
  actions: { flexDirection: 'row', gap: space[8] },
  flex1: { flex: 1 },
  notice: { backgroundColor: colors.bgDone, borderRadius: 10, paddingHorizontal: space[12], paddingVertical: 10 },
});
