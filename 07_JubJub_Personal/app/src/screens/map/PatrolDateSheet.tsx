// A-02 지도 - 지난 순찰: 달력에서 날짜 하나 고르기
import { useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import { BottomSheet, Icon, Text } from '@/components';
import { icons } from '@/icons';
import { colors } from '@/theme';

import { startOfDay } from './pastPatrol';

const DAYS = ['일', '월', '화', '수', '목', '금', '토'];

type Props = { visible: boolean; value: Date; today: Date; onClose: () => void; onPick: (date: Date) => void };

export function PatrolDateSheet({ visible, value, today, onClose, onPick }: Props) {
  const [month, setMonth] = useState(() => new Date(value.getFullYear(), value.getMonth(), 1));
  const first = month.getDay();
  const days = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate();
  const cells: (Date | null)[] = [
    ...Array.from({ length: first }, () => null),
    ...Array.from({ length: days }, (_, i) => new Date(month.getFullYear(), month.getMonth(), i + 1)),
  ];
  const lastMonth = month.getFullYear() === today.getFullYear() && month.getMonth() === today.getMonth();
  const end = startOfDay(today).getTime();

  return (
    <BottomSheet
      visible={visible}
      title="날짜를 골라요"
      description="고른 날의 순찰 경로를 볼 수 있어요"
      onClose={onClose}
    >
      <View style={s.rowBetween}>
        <Pressable
          onPress={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}
          hitSlop={10}
          accessibilityRole="button"
          accessibilityLabel="이전 달"
        >
          <Icon source={icons.datePrev} size={18} />
        </Pressable>
        <Text variant="14-bold">
          {month.getFullYear()}년 {month.getMonth() + 1}월
        </Text>
        <Pressable
          onPress={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}
          disabled={lastMonth}
          hitSlop={10}
          style={lastMonth ? s.off : null}
          accessibilityRole="button"
          accessibilityLabel="다음 달"
        >
          <Icon source={icons.dateNext} size={18} />
        </Pressable>
      </View>
      <View style={s.row}>
        {DAYS.map((d) => (
          <Text key={d} variant="11-regular" color="textSub" style={s.cellText}>
            {d}
          </Text>
        ))}
      </View>
      <View style={s.calendar}>
        {cells.map((d, i) => {
          if (!d) return <View key={`e${i}`} style={s.cell} />;
          const future = d.getTime() > end;
          const picked = d.getTime() === startOfDay(value).getTime();
          return (
            <Pressable
              key={d.toISOString()}
              style={[s.cell, picked ? s.cellPicked : null]}
              onPress={() => onPick(d)}
              disabled={future}
              accessibilityRole="button"
              accessibilityState={{ selected: picked, disabled: future }}
              accessibilityLabel={`${d.getMonth() + 1}월 ${d.getDate()}일`}
            >
              <Text variant="13-semibold" color={picked ? 'card' : future ? 'textDisabled' : 'text'} style={s.cellText}>
                {d.getDate()}
              </Text>
            </Pressable>
          );
        })}
      </View>
    </BottomSheet>
  );
}

const s = StyleSheet.create({
  rowBetween: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  off: { opacity: 0.3 },
  row: { flexDirection: 'row' },
  calendar: { flexDirection: 'row', flexWrap: 'wrap' },
  cell: { width: `${100 / 7}%`, height: 40, alignItems: 'center', justifyContent: 'center', borderRadius: 20 },
  cellPicked: { backgroundColor: colors.brand },
  cellText: { flex: 1, textAlign: 'center' },
});
