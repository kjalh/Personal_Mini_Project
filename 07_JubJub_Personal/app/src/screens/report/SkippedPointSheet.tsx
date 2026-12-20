// A-10 보고 - 처리 못 한 일: 돌지 못한 순찰 지점을 누르면 그날 건너뛴 지점을 모두 보여 줘요
import { StyleSheet, View } from 'react-native';

import type { ReportSkippedPoint } from '@/api/reports';
import { BottomSheet, Button, Icon, Text } from '@/components';
import { useSkippedPointList } from '@/hooks/useSkippedPointList';
import { icons } from '@/icons';
import { colors, radius, space } from '@/theme';
import { reasonText } from '@/utils/robotText';

import { reportHhmm, reportWhen } from './reportTime';

function Row({ p }: { p: ReportSkippedPoint }) {
  return (
    <View style={s.row}>
      <Icon source={icons.reportRoute} size={20} />
      <View style={s.body}>
        <View style={s.head}>
          <Text variant="14-bold" style={s.flex}>
            {p.pointName}
          </Text>
          <Text variant="11-regular" color="textSub">
            {reportWhen(p.occurredAt)}
          </Text>
        </View>
        <Text variant="12-regular" color="textSub" lineHeight="loose">
          {p.robotName} · {reportHhmm(p.patrolStartedAt)} 순찰의 {p.order}번째 지점
        </Text>
        <Text variant="12-regular" lineHeight="loose">
          이유: {reasonText(p.reason)}
        </Text>
      </View>
    </View>
  );
}

/** 열릴 때만 그려서, 열 때마다 새로 불러와요 */
export function SkippedPointSheet({
  from,
  to,
  rangeLabel,
  onClose,
}: {
  from: Date;
  to: Date;
  rangeLabel: string;
  onClose: () => void;
}) {
  const { data, error, loading, reload } = useSkippedPointList(from, to);

  return (
    <BottomSheet
      visible
      title="돌지 못한 순찰 지점"
      description={data && !loading ? `${rangeLabel} · ${data.length}곳` : rangeLabel}
      onClose={onClose}
    >
      {error ? (
        <View style={s.gap}>
          <Text variant="13-regular" color="error">
            {error.message}
          </Text>
          <Button label="다시 불러오기" variant="soft" onPress={reload} />
        </View>
      ) : loading || !data ? (
        <Text variant="13-regular" color="textSub">
          순찰 기록을 불러오고 있어요…
        </Text>
      ) : data.length === 0 ? (
        <Text variant="13-regular" color="textSub">
          이 기간에 건너뛴 순찰 지점이 없어요
        </Text>
      ) : (
        <View style={s.gap}>
          {data.map((p) => (
            <Row key={p.id} p={p} />
          ))}
        </View>
      )}
      <Button label="닫기" variant="soft" onPress={onClose} />
    </BottomSheet>
  );
}

const s = StyleSheet.create({
  flex: { flex: 1 },
  gap: { gap: space[8] },
  row: {
    flexDirection: 'row',
    gap: space[12],
    padding: space[16],
    borderRadius: radius[16],
    backgroundColor: colors.bg,
  },
  body: { flex: 1, gap: 4 },
  head: { flexDirection: 'row', alignItems: 'center', gap: space[8] },
});
