// A-01 홈 · 제안 근거 - 제안 무시 시트: 이유는 골라도 되고 비워도 돼요 (POST /proposals/{id}/dismiss, 0~100자).
// 적은 이유는 에이전트가 다음 제안 때 같은 제안을 되풀이하지 않는 데 써요.
import { useState } from 'react';
import { Pressable, StyleSheet, TextInput, View } from 'react-native';

import type { Proposal, ProposalKind } from '@/api/types';
import { BottomSheet, Icon, Text } from '@/components';
import { icons } from '@/icons';
import { colors, space, typography } from '@/theme';

const REASON_MAX = 100;

/** 종류마다 자주 고를 이유 하나 */
const PRESET: Record<ProposalKind, string> = {
  add_schedule: '그 시간엔 사람이 많아 순찰이 어려워요',
  reorder_points: '지금 순서가 현장에 더 잘 맞아요',
  check_point: '이미 현장을 확인했어요',
};

type Choice = 'none' | 'preset' | 'custom';

type Props = {
  proposal: Proposal | null;
  sending?: boolean;
  onClose: () => void;
  onDismiss: (reason?: string) => void;
};

/** 제안을 띄울 때마다 새로 그려서(key) 고른 이유가 남지 않게 해요 */
export function DismissProposalSheet({ proposal, ...rest }: Props) {
  return (
    <BottomSheet
      visible={!!proposal}
      title="이 제안을 무시할까요?"
      description={proposal?.title}
      onClose={rest.onClose}
    >
      {proposal ? <SheetBody key={proposal.id} proposal={proposal} {...rest} /> : null}
    </BottomSheet>
  );
}

function SheetBody({ proposal, sending, onClose, onDismiss }: Props & { proposal: Proposal }) {
  const [choice, setChoice] = useState<Choice>('none');
  const [text, setText] = useState('');
  const preset = PRESET[proposal.kind];
  const toggle = (next: Choice) => setChoice((now) => (now === next ? 'none' : next));
  const reason = choice === 'preset' ? preset : choice === 'custom' ? text.trim() : '';

  return (
    <>
      <Text variant="13-semibold" color="textSub">
        이유를 알려 주면 다음 제안에 반영해요 (선택)
      </Text>
      <Option selected={choice === 'preset'} title={preset} onPress={() => toggle('preset')} />
      <Option selected={choice === 'custom'} title="다른 이유 (직접 입력)" onPress={() => toggle('custom')} />
      {choice === 'custom' ? (
        <View style={s.inputBox}>
          <TextInput
            value={text}
            onChangeText={setText}
            maxLength={REASON_MAX}
            multiline
            autoFocus
            placeholder="예) 공연이 있는 주말에는 길이 막혀요"
            placeholderTextColor={colors.textDisabled}
            style={s.input}
            accessibilityLabel="무시하는 이유"
          />
          <Text variant="11-regular" color="textSub" style={s.count}>
            {text.length}/{REASON_MAX}
          </Text>
        </View>
      ) : null}
      <View style={s.note}>
        <Text variant="12-regular" color="textSub" lineHeight="relaxed">
          무시한 제안은 &apos;지난 제안&apos;에서 다시 볼 수 있어요. 경로와 시간표는 그대로예요.
        </Text>
      </View>
      <View style={s.actions}>
        <Pressable style={[s.action, s.cancel]} onPress={onClose} disabled={sending} accessibilityRole="button">
          <Text variant="16-bold" color="brandText">
            취소
          </Text>
        </Pressable>
        <Pressable
          style={[s.action, s.confirm]}
          onPress={() => onDismiss(reason || undefined)}
          disabled={sending}
          accessibilityRole="button"
          accessibilityState={{ disabled: !!sending }}
        >
          <Text variant="16-bold" color="card">
            {sending ? '보내는 중…' : '무시하기'}
          </Text>
        </Pressable>
      </View>
    </>
  );
}

function Option({ selected, title, onPress }: { selected: boolean; title: string; onPress: () => void }) {
  return (
    <Pressable
      style={[s.option, selected ? s.optionOn : null]}
      onPress={onPress}
      accessibilityRole="radio"
      accessibilityState={{ selected }}
    >
      <Icon source={selected ? icons.radioOn : icons.radioOff} size={20} />
      <Text variant="14-semibold" color={selected ? 'brandText' : 'text'} style={s.optionText}>
        {title}
      </Text>
    </Pressable>
  );
}

const s = StyleSheet.create({
  option: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space[12],
    paddingHorizontal: space[16],
    paddingVertical: 14,
    borderRadius: 14,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.card,
  },
  optionOn: { backgroundColor: colors.bgBrandSoft, borderColor: colors.brand, borderWidth: 1.5 },
  optionText: { flex: 1 },
  inputBox: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 14,
    paddingHorizontal: space[16],
    paddingVertical: space[12],
    gap: space[4],
  },
  // 웹에서 입력칸 기본 테두리(outline)는 지워요 (FormFields와 같아요)
  input: {
    ...typography['14-regular'],
    minHeight: 48,
    color: colors.text,
    textAlignVertical: 'top',
    padding: 0,
    outlineStyle: 'none',
  } as object,
  count: { textAlign: 'right' },
  note: { backgroundColor: colors.bg, borderRadius: 10, paddingHorizontal: space[12], paddingVertical: 10 },
  actions: { flexDirection: 'row', gap: space[8] },
  action: { flex: 1, height: 52, borderRadius: 14, alignItems: 'center', justifyContent: 'center' },
  cancel: { backgroundColor: colors.bgBrandSoft },
  confirm: { backgroundColor: colors.brand },
});
