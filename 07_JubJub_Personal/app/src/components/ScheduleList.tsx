import { useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import type { PatrolSlot } from '@/api/types';
import { icons } from '@/icons';
import { colors, radius, space } from '@/theme';
import { REPEAT_LABEL } from '@/utils/route';

import type { TimeSheetValue } from './AddTimeSheet';
import { AddTimeSheet } from './AddTimeSheet';
import { Icon } from './Icon';
import { Text } from './Text';
import { Toggle } from './Toggle';

type ScheduleListProps = {
  slots: PatrolSlot[];
  onChange: (slots: PatrolSlot[]) => void;
};

const byTime = (a: PatrolSlot, b: PatrolSlot) => a.time.localeCompare(b.time);

/**
 * 순찰 시간표 목록 (C-03 처음 설정 6단계 · A-04 시간표 설정 탭).
 * 경로 추가 · 이름과 시간 고치기 · 삭제를 여기서 해요. 같은 시각은 두 번 넣을 수 없어요.
 */
export function ScheduleList({ slots, onChange }: ScheduleListProps) {
  // null: 시트 닫힘 · 'new': 새로 추가 · 그 외: 고칠 항목 id
  const [sheet, setSheet] = useState<'new' | string | null>(null);
  const editingSlot = sheet && sheet !== 'new' ? slots.find((x) => x.id === sheet) : undefined;
  // 시트를 열 때마다 바꿔서 시트 입력값을 새로 채워요
  const [openCount, setOpenCount] = useState(0);
  const open = (target: 'new' | string) => {
    setOpenCount((n) => n + 1);
    setSheet(target);
  };
  const takenTimes = slots.filter((x) => x.id !== editingSlot?.id).map((x) => x.time);

  const toggle = (id: string, on: boolean) => onChange(slots.map((x) => (x.id === id ? { ...x, on } : x)));
  const remove = (id: string) => onChange(slots.filter((x) => x.id !== id));
  const submit = (value: TimeSheetValue) => {
    if (editingSlot) onChange(slots.map((x) => (x.id === editingSlot.id ? { ...x, ...value } : x)).sort(byTime));
    else onChange([...slots, { id: `s${Date.now()}`, on: true, ...value }].sort(byTime));
    setSheet(null);
  };

  return (
    <View style={s.list}>
      <View style={s.head}>
        <Text variant="17-bold">순찰 시간표</Text>
        <Text variant="12-regular" color="textSub">
          {slots.length}개 항목
        </Text>
      </View>
      {slots.length === 0 ? (
        <View style={s.empty}>
          <Text variant="13-regular" color="textSub">
            아직 순찰 경로가 없어요. 아래 버튼으로 추가해 주세요.
          </Text>
        </View>
      ) : null}
      {slots.map((slot) => (
        <View key={slot.id} style={s.slot}>
          <Toggle value={slot.on} onChange={(on) => toggle(slot.id, on)} accessibilityLabel={`${slot.time} 순찰`} />
          <View style={s.timeChip}>
            <Text variant="15-bold" color={slot.on ? 'brandText' : 'textDisabled'}>
              {slot.time}
            </Text>
          </View>
          <View style={s.info}>
            <Text variant="13-bold" color={slot.on ? 'text' : 'textDisabled'} numberOfLines={1}>
              {slot.label}
            </Text>
            <Text variant="12-regular" color="textSub">
              {REPEAT_LABEL[slot.repeat]}
            </Text>
          </View>
          <Pressable
            onPress={() => open(slot.id)}
            hitSlop={8}
            accessibilityRole="button"
            accessibilityLabel={`${slot.time} ${slot.label} 고치기`}
          >
            <Icon source={icons.pencil} size={22} />
          </Pressable>
          <Pressable
            onPress={() => remove(slot.id)}
            hitSlop={8}
            accessibilityRole="button"
            accessibilityLabel={`${slot.time} ${slot.label} 삭제`}
          >
            <Icon source={icons.circleMinus} size={22} />
          </Pressable>
        </View>
      ))}
      <Pressable style={s.add} onPress={() => open('new')} accessibilityRole="button">
        <Text variant="15-bold" color="card">
          + 순찰 경로 추가
        </Text>
      </Pressable>
      <AddTimeSheet
        key={openCount}
        visible={sheet !== null}
        initial={editingSlot ? { time: editingSlot.time, repeat: editingSlot.repeat, label: editingSlot.label } : null}
        takenTimes={takenTimes}
        onCancel={() => setSheet(null)}
        onSubmit={submit}
      />
    </View>
  );
}

const s = StyleSheet.create({
  list: { gap: space[12] },
  head: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
  empty: { backgroundColor: colors.card, borderRadius: radius[16], padding: space[16], alignItems: 'center' },
  slot: {
    backgroundColor: colors.card,
    borderRadius: radius[16],
    padding: space[12],
    flexDirection: 'row',
    alignItems: 'center',
    gap: space[12],
  },
  timeChip: {
    backgroundColor: colors.bgBrandSoft,
    borderRadius: 12,
    width: 64,
    height: 44,
    alignItems: 'center',
    justifyContent: 'center',
  },
  info: { flex: 1, gap: 3 },
  add: { height: 52, borderRadius: 14, backgroundColor: colors.brand, alignItems: 'center', justifyContent: 'center' },
});
