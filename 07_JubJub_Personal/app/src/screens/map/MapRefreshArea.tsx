import { useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ActivityIndicator, PanResponder, StyleSheet, View } from 'react-native';

import { Text } from '@/components';
import { colors, softShadow } from '@/theme';

import { captureMapPull, releasedMapPull, trackMapPull } from './mapRefreshGesture';

/** 지도에서 한 손가락으로 아래로 당길 때만 동작해요. 목록 드래그와 두 손가락 확대는 별도예요. */
export function MapRefreshArea({
  children,
  onRefresh,
  enabled = true,
}: {
  children: ReactNode;
  onRefresh: () => Promise<void>;
  enabled?: boolean;
}) {
  const [distance, setDistance] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState(false);
  const busy = useRef(false);
  const sequence = useRef({ active: false, multiTouch: false });
  const mounted = useRef(true);
  const refresh = useRef(onRefresh);
  useEffect(() => {
    refresh.current = onRefresh;
  }, [onRefresh]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const responder = useMemo(
    () =>
      // 콜백 안에서만 ref를 읽으며 렌더 중에는 실행하지 않아요.
      // eslint-disable-next-line react-hooks/refs
      PanResponder.create({
        onStartShouldSetPanResponderCapture: (_, gesture) => {
          trackMapPull(sequence.current, gesture.numberActiveTouches);
          return false;
        },
        onMoveShouldSetPanResponderCapture: (_, gesture) => {
          trackMapPull(sequence.current, gesture.numberActiveTouches);
          return !busy.current && captureMapPull(gesture, sequence.current);
        },
        onPanResponderStart: (_, gesture) => {
          trackMapPull(sequence.current, gesture.numberActiveTouches);
          if (sequence.current.multiTouch) setDistance(0);
        },
        onPanResponderGrant: () => {
          setError(false);
        },
        onPanResponderMove: (_, gesture) => {
          trackMapPull(sequence.current, gesture.numberActiveTouches);
          setDistance(sequence.current.multiTouch ? 0 : Math.max(0, gesture.dy));
        },
        onPanResponderTerminate: () => setDistance(0),
        onPanResponderRelease: (_, gesture) => {
          setDistance(0);
          if (!releasedMapPull(gesture.dy, sequence.current) || busy.current) return;
          busy.current = true;
          setRefreshing(true);
          let timer: ReturnType<typeof setTimeout>;
          const deadline = new Promise<never>((_, reject) => {
            timer = setTimeout(() => reject(new Error('refresh_timeout')), 15000);
          });
          void Promise.race([Promise.resolve().then(() => refresh.current()), deadline])
            .catch(() => {
              if (mounted.current) setError(true);
            })
            .finally(() => {
              clearTimeout(timer);
              busy.current = false;
              if (mounted.current) setRefreshing(false);
            });
        },
      }),
    [],
  );
  return (
    <View
      style={s.root}
      {...(enabled ? responder.panHandlers : {})}
      onTouchEnd={(event) => trackMapPull(sequence.current, event.nativeEvent.touches.length)}
      onTouchCancel={() => {
        trackMapPull(sequence.current, 0);
        setDistance(0);
      }}
    >
      {children}
      {refreshing || distance > 8 || error ? (
        <View style={s.indicator} pointerEvents="none" accessibilityLiveRegion="polite">
          {refreshing ? <ActivityIndicator size="small" color={colors.brand} /> : null}
          <Text variant="12-semibold" color={error ? 'error' : 'brandText'}>
            {error
              ? '다시 아래로 당겨 새로고침해 주세요'
              : refreshing
                ? '새로고침 중'
                : releasedMapPull(distance)
                  ? '놓으면 새로고침'
                  : '아래로 당겨 새로고침'}
          </Text>
        </View>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, minHeight: 0, overflow: 'hidden' },
  indicator: {
    position: 'absolute',
    zIndex: 20,
    top: 8,
    alignSelf: 'center',
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    backgroundColor: colors.card,
    borderRadius: 20,
    paddingVertical: 10,
    paddingHorizontal: 16,
    ...softShadow,
  },
});
