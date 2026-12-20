import { forwardRef, useImperativeHandle, useMemo, useRef, useState } from 'react';
import type { ElementRef, ReactNode } from 'react';
import { PanResponder, StyleSheet, View } from 'react-native';
import type { GestureResponderEvent } from 'react-native';

import { initialViewport, moveViewport } from './mapViewport';
import type { TouchFrame } from './mapViewport';

export type PastMapViewportHandle = { reset: () => void; zoomIn: () => void; zoomOut: () => void };

export const PastMapViewport = forwardRef<PastMapViewportHandle, { children: ReactNode; enabled: boolean }>(
  function PastMapViewport({ children, enabled }, ref) {
    const root = useRef<ElementRef<typeof View>>(null);
    const box = useRef({ width: 0, height: 0, left: 0, top: 0 });
    const [viewport, setViewport] = useState(initialViewport);
    const current = useRef(initialViewport);
    const baseline = useRef({ viewport: initialViewport, frame: { x: 0, y: 0, distance: 0 }, count: 0 });
    const update = (next: typeof initialViewport) => {
      current.current = next;
      setViewport(next);
    };
    const zoom = (amount: number) => {
      const frame = { x: box.current.width / 2, y: box.current.height / 2, distance: 1 };
      const scale = current.current.scale;
      update(moveViewport(current.current, frame, { ...frame, distance: (scale + amount) / scale }, box.current));
    };
    useImperativeHandle(ref, () => ({
      reset: () => update(initialViewport),
      zoomIn: () => zoom(0.25),
      zoomOut: () => zoom(-0.25),
    }));
    const responder = useMemo(() => {
      const frame = (event: GestureResponderEvent): TouchFrame => {
        const [a, b] = event.nativeEvent.touches;
        return {
          x: (b ? (a.pageX + b.pageX) / 2 : a.pageX) - box.current.left,
          y: (b ? (a.pageY + b.pageY) / 2 : a.pageY) - box.current.top,
          distance: b ? Math.hypot(a.pageX - b.pageX, a.pageY - b.pageY) : 0,
        };
      };
      const rebase = (event: GestureResponderEvent) => {
        if (event.nativeEvent.touches.length)
          baseline.current = {
            viewport: current.current,
            frame: frame(event),
            count: event.nativeEvent.touches.length,
          };
      };
      return PanResponder.create({
        onStartShouldSetPanResponder: () => true,
        onMoveShouldSetPanResponder: () => true,
        onPanResponderGrant: rebase,
        onPanResponderStart: rebase,
        onPanResponderEnd: rebase,
        onPanResponderMove: (event) => {
          const count = event.nativeEvent.touches.length;
          if (!count) return;
          if (count !== baseline.current.count) {
            rebase(event);
            return;
          }
          update(moveViewport(baseline.current.viewport, baseline.current.frame, frame(event), box.current));
        },
        onPanResponderTerminationRequest: () => false,
      });
    }, []);
    return (
      <View
        ref={root}
        style={s.root}
        {...(enabled ? responder.panHandlers : {})}
        onLayout={(event) => {
          const { width, height } = event.nativeEvent.layout;
          root.current?.measureInWindow((left, top) => {
            box.current = { width, height, left, top };
          });
        }}
      >
        <View
          style={[
            s.content,
            { transform: [{ translateX: viewport.x }, { translateY: viewport.y }, { scale: viewport.scale }] },
          ]}
        >
          {children}
        </View>
      </View>
    );
  },
);

const s = StyleSheet.create({
  root: { flex: 1, overflow: 'hidden' },
  content: { flex: 1 },
});
