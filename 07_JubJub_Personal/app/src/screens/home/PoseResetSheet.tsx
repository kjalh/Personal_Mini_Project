// A-01 홈 - 위치 초기화 확인: 사람이 로봇을 분리수거장으로 옮긴 뒤에만 누르도록 한 번 더 물어봐요.
import { Pressable, StyleSheet, View } from 'react-native';

import { BottomSheet, Text } from '@/components';
import { colors, space } from '@/theme';

type Props = {
  visible: boolean;
  robotName: string;
  sending?: boolean;
  onClose: () => void;
  onReset: () => void;
};

/**
 * 위치 초기화 확인 시트 (POST /robots/{id}/pose/reset).
 * 로봇은 지금 자리를 분리수거장으로 알고 위치를 다시 잡아요. 멈춰 있던 순찰은 끝나요.
 */
export function PoseResetSheet({ visible, robotName, sending, onClose, onReset }: Props) {
  return (
    <BottomSheet
      visible={visible}
      title={`${robotName} 위치를 다시 잡을까요?`}
      description="로봇을 분리수거장에 옮긴 뒤 눌러 주세요. 로봇이 지금 자리를 분리수거장으로 알고 위치를 다시 잡아요."
      onClose={onClose}
    >
      <View style={s.steps}>
        <Text variant="13-regular" color="textSub">
          1. 로봇을 분리수거장(순찰 출발 위치)에 놓아요
        </Text>
        <Text variant="13-regular" color="textSub">
          2. 처음 지도를 만들 때와 같은 방향을 보게 놓아요
        </Text>
      </View>
      <View style={s.note}>
        <Text variant="12-regular" color="textSub">
          멈춰 있던 순찰은 끝나고, 로봇은 다음 순찰을 기다려요.
        </Text>
      </View>
      <View style={s.actions}>
        <Pressable style={[s.action, s.cancel]} onPress={onClose} disabled={sending} accessibilityRole="button">
          <Text variant="16-bold" color="brandText">
            취소
          </Text>
        </Pressable>
        <Pressable
          style={[s.action, s.reset]}
          onPress={onReset}
          disabled={sending}
          accessibilityRole="button"
          accessibilityState={{ disabled: !!sending }}
        >
          <Text variant="16-bold" color="card">
            {sending ? '보내는 중…' : '위치 초기화'}
          </Text>
        </Pressable>
      </View>
    </BottomSheet>
  );
}

const s = StyleSheet.create({
  steps: { gap: space[4] },
  note: { backgroundColor: colors.bg, borderRadius: 10, paddingHorizontal: space[12], paddingVertical: 10 },
  actions: { flexDirection: 'row', gap: space[8] },
  action: { flex: 1, height: 52, borderRadius: 14, alignItems: 'center', justifyContent: 'center' },
  cancel: { backgroundColor: colors.bgBrandSoft },
  reset: { backgroundColor: colors.brand },
});
