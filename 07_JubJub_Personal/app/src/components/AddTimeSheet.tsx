import { useState } from 'react';
import { StyleSheet, TextInput, View } from 'react-native';

import type { ScheduleRepeat } from '@/api/types';
import { colors, radius, space, typography } from '@/theme';
import { showAlert } from '@/utils/alert';
import { REPEAT_LABEL } from '@/utils/route';

import { BottomSheet } from './BottomSheet';
import { Button } from './Button';
import { FilterChip } from './FilterChip';
import { Text } from './Text';

export type TimeSheetValue = { time: string; repeat: ScheduleRepeat; label: string };

type AddTimeSheetProps = {
  visible: boolean;
  onCancel: () => void;
  onSubmit: (value: TimeSheetValue) => void;
  /** 고칠 순찰 시간. 없으면 새로 추가해요. 시트를 열 때마다 key를 바꿔 넘겨야 값이 새로 채워져요. */
  initial?: TimeSheetValue | null;
  /** 이미 등록된 시각들 ('HH:mm'). 같은 시각은 추가할 수 없어요. 고칠 때는 자기 시각을 빼고 넘겨요. */
  takenTimes?: string[];
};

const pad = (n: number) => String(n).padStart(2, '0');
const NAME_MAX = 20;

/** 지금부터 가장 가까운 10분 단위 시각 */
function nextRoundTime() {
  const d = new Date(Date.now() + 10 * 60 * 1000);
  return { hour: pad(d.getHours()), minute: pad(Math.floor(d.getMinutes() / 10) * 10) };
}

/** 숫자만 남기고 범위 안으로 (빈 칸은 그대로 두어 다시 입력할 수 있게) */
const clampInput = (text: string, max: number) => {
  const digits = text.replace(/\D/g, '').slice(0, 2);
  if (digits === '') return '';
  return String(Math.min(Number(digits), max));
};

/** 순찰 시간 추가 · 고치기 (Figma "A-04 순찰 경로 편집 - 순찰 시간 추가") */
export function AddTimeSheet({ visible, onCancel, onSubmit, initial, takenTimes = [] }: AddTimeSheetProps) {
  // 열 때마다 key를 바꿔 새로 그려서, 고칠 값(없으면 새 기본값)으로 채워요
  const [hour, setHour] = useState(() => initial?.time.split(':')[0] ?? nextRoundTime().hour);
  const [minute, setMinute] = useState(() => initial?.time.split(':')[1] ?? nextRoundTime().minute);
  const [repeat, setRepeat] = useState<ScheduleRepeat>(initial?.repeat ?? 'daily');
  const [name, setName] = useState(initial?.label ?? '');
  const editing = !!initial;
  const valid = hour !== '' && minute !== '';

  const submit = () => {
    const time = `${pad(Number(hour))}:${pad(Number(minute))}`;
    if (takenTimes.includes(time)) {
      showAlert('이미 있는 시간입니다. 시간을 수정해주세요.');
      return;
    }
    onSubmit({ time, repeat, label: name.trim() || `${REPEAT_LABEL[repeat]} 순찰` });
  };

  return (
    <BottomSheet
      visible={visible}
      title={editing ? '순찰 시간을 고쳐요' : '순찰 시간을 추가해요'}
      description="순찰할 시각과 이름을 정해요"
      onClose={onCancel}
    >
      <View style={s.timeBox}>
        <TextInput
          value={hour}
          onChangeText={(t) => setHour(clampInput(t, 23))}
          onBlur={() => hour !== '' && setHour(pad(Number(hour)))}
          keyboardType="number-pad"
          maxLength={2}
          style={s.timeInput}
          accessibilityLabel="시"
        />
        <Text variant="30-bold" color="brandText">
          :
        </Text>
        <TextInput
          value={minute}
          onChangeText={(t) => setMinute(clampInput(t, 59))}
          onBlur={() => minute !== '' && setMinute(pad(Number(minute)))}
          keyboardType="number-pad"
          maxLength={2}
          style={s.timeInput}
          accessibilityLabel="분"
        />
      </View>
      <Text variant="14-bold">경로 이름</Text>
      <TextInput
        value={name}
        onChangeText={setName}
        placeholder={`예: ${REPEAT_LABEL[repeat]} 순찰`}
        placeholderTextColor={colors.textDisabled}
        style={s.nameInput}
        maxLength={NAME_MAX}
        multiline={false}
        numberOfLines={1}
        accessibilityLabel="경로 이름"
      />
      <Text variant="14-bold">반복</Text>
      <View style={s.chips}>
        {(Object.keys(REPEAT_LABEL) as ScheduleRepeat[]).map((r) => (
          <FilterChip
            key={r}
            label={REPEAT_LABEL[r]}
            selected={repeat === r}
            onPress={() => setRepeat(r)}
            minWidth={98}
          />
        ))}
      </View>
      <View style={s.actions}>
        <View style={s.flex}>
          <Button label="취소" variant="soft" onPress={onCancel} />
        </View>
        <View style={s.flex}>
          <Button label={editing ? '저장' : '추가'} disabled={!valid} onPress={submit} />
        </View>
      </View>
    </BottomSheet>
  );
}

const s = StyleSheet.create({
  timeBox: {
    height: 68,
    borderRadius: radius[16],
    backgroundColor: colors.bgBrandSoft,
    paddingHorizontal: space[16],
    flexDirection: 'row',
    alignItems: 'center',
    gap: space[8],
  },
  // 안드로이드 입력칸 여백을 빼서 큰 숫자가 칸 안에 들어가게 해요
  timeInput: {
    ...typography['30-bold'],
    color: colors.brandText,
    width: 48,
    padding: 0,
    includeFontPadding: false,
    textAlignVertical: 'center',
    textAlign: 'center',
    outlineStyle: 'none',
  } as object,
  nameInput: {
    ...typography['15-bold'],
    backgroundColor: colors.bgBrandSoft,
    borderRadius: radius[16],
    paddingHorizontal: space[16],
    paddingVertical: 0,
    height: 52,
    color: colors.brandText,
    includeFontPadding: false,
    textAlignVertical: 'center',
    outlineStyle: 'none',
  } as object,
  chips: { flexDirection: 'row', gap: space[8] },
  actions: { flexDirection: 'row', gap: 10, marginTop: space[4] },
  flex: { flex: 1 },
});
