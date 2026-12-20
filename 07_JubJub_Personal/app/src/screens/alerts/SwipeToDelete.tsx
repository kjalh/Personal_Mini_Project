// A-05 알림 목록: 알림을 왼쪽으로 밀어서 지우는 줄
import type { ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';
import { Animated, PanResponder, StyleSheet, View } from 'react-native';
import type { LayoutChangeEvent } from 'react-native';

import { Text } from '@/components';
import { colors, radius, space } from '@/theme';

/** 너비의 이만큼 밀거나 빠르게 밀면 지워요 */
const DELETE_RATIO = 0.35;
const FLING_SPEED = 0.6;

type Props = {
  children: ReactNode;
  onDelete: () => void;
  accessibilityLabel: string;
};

export function SwipeToDelete({ children, onDelete, accessibilityLabel }: Props) {
  const [x] = useState(() => new Animated.Value(0));
  const [removing, setRemoving] = useState(false);
  // PanResponder는 한 번만 만들어서, 너비 · 최신 onDelete는 ref로 읽어요 (이벤트 안에서만)
  // 이벤트에서만 읽는 값 (줄 너비, 최신 onDelete). 바뀌어도 다시 그릴 필요가 없어요.
  const width = useRef(0);
  const deleteRef = useRef(onDelete);
  useEffect(() => {
    deleteRef.current = onDelete;
  }, [onDelete]);

  // PanResponder는 처음 한 번만 만들어요
  const [motion] = useState(() => {
    const close = () => Animated.spring(x, { toValue: 0, useNativeDriver: true, bounciness: 4 }).start();
    const remove = () => {
      setRemoving(true);
      Animated.timing(x, { toValue: -width.current, duration: 180, useNativeDriver: true }).start(() =>
        deleteRef.current(),
      );
    };
    const pan = PanResponder.create({
      // 가로로 확실히 밀 때만 잡아요. 세로 스크롤 · 누르기는 그대로 둬요.
      onMoveShouldSetPanResponder: (_, g) => Math.abs(g.dx) > 10 && Math.abs(g.dx) > Math.abs(g.dy) * 1.5,
      onPanResponderTerminationRequest: () => false,
      onPanResponderMove: (_, g) => x.setValue(Math.min(0, g.dx)),
      onPanResponderRelease: (_, g) => {
        if (g.dx < -width.current * DELETE_RATIO || g.vx < -FLING_SPEED) remove();
        else close();
      },
      onPanResponderTerminate: close,
    });
    return { remove, handlers: pan.panHandlers };
  });

  return (
    <View
      onLayout={(e: LayoutChangeEvent) => (width.current = e.nativeEvent.layout.width)}
      accessibilityActions={[{ name: 'delete', label: '알림 지우기' }]}
      onAccessibilityAction={(e) => e.nativeEvent.actionName === 'delete' && motion.remove()}
      accessibilityLabel={accessibilityLabel}
    >
      {/* 밀면 뒤에서 드러나는 삭제 표시 */}
      <View style={s.behind} pointerEvents="none">
        <Text variant="13-bold" color="card">
          {removing ? '지웠어요' : '삭제'}
        </Text>
      </View>
      <Animated.View style={{ transform: [{ translateX: x }] }} {...motion.handlers}>
        {children}
      </Animated.View>
    </View>
  );
}

const s = StyleSheet.create({
  behind: {
    ...StyleSheet.absoluteFill,
    backgroundColor: colors.error,
    borderRadius: radius[16],
    alignItems: 'flex-end',
    justifyContent: 'center',
    paddingRight: space[20],
  },
});
