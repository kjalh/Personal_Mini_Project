// A-10 보고 - 처리 못 한 일: 로봇 오류를 누르면 그 기간에 난 오류를 모두 보여 줘요
import { StyleSheet, View } from 'react-native';

import type { ReportRobotError } from '@/api/reports';
import { BottomSheet, Button, Icon, Text } from '@/components';
import { useRobotErrorList } from '@/hooks/useRobotErrorList';
import { icons } from '@/icons';
import { colors, radius, space } from '@/theme';
import { ROBOT_ERROR_LABEL } from '@/utils/labels';
import { detailText } from '@/utils/robotText';

import { reportWhen } from './reportTime';

/** 오류 뒤에 로봇이 한 일 (robot_errors.action) */
const ACTION_TEXT: Record<string, string> = {
  returning: '분리수거장으로 돌아갔어요',
  stopped: '그 자리에 멈췄어요',
};

function Row({ e }: { e: ReportRobotError }) {
  const detail = detailText(e.detail);
  return (
    <View style={s.row}>
      <Icon source={icons.reportAlert} size={20} />
      <View style={s.body}>
        <View style={s.head}>
          <Text variant="14-bold" style={s.flex}>
            {ROBOT_ERROR_LABEL[e.code] ?? e.code}
          </Text>
          <Text variant="11-regular" color="textSub">
            {reportWhen(e.occurredAt)}
          </Text>
        </View>
        <Text variant="12-regular" color="textSub" lineHeight="loose">
          {e.robotName}
          {ACTION_TEXT[e.action] ? ` · ${ACTION_TEXT[e.action]}` : ''}
        </Text>
        {detail ? (
          <Text variant="12-regular" lineHeight="loose">
            이유: {detail}
          </Text>
        ) : null}
      </View>
    </View>
  );
}

/** 열릴 때만 그려서, 열 때마다 새로 불러와요 */
export function RobotErrorSheet({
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
  const { data, error, loading, reload } = useRobotErrorList(from, to);

  return (
    <BottomSheet
      visible
      title="로봇 오류"
      description={data && !loading ? `${rangeLabel} · ${data.length}번` : rangeLabel}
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
          오류 기록을 불러오고 있어요…
        </Text>
      ) : data.length === 0 ? (
        <Text variant="13-regular" color="textSub">
          이 기간에 난 로봇 오류가 없어요
        </Text>
      ) : (
        <View style={s.gap}>
          {data.map((e) => (
            <Row key={e.id} e={e} />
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
