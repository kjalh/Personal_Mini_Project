import { createElement, useEffect, useRef, useState } from 'react';
import type { ComponentProps } from 'react';
import { StyleSheet, View } from 'react-native';

import { Text } from '@/components';
import document from '@/generated/classroom3dDocument.json';
import { classroom3dPayload } from '@/utils/classroom3d';

import { ClassroomCanvas } from './ClassroomCanvas';

type Props = ComponentProps<typeof ClassroomCanvas>;
export function Classroom3dCanvas(props: Props) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const payload = JSON.stringify(classroom3dPayload(props));
  useEffect(() => {
    const receive = (event: MessageEvent) => {
      if (event.source !== frame.current?.contentWindow) return;
      if (event.data === 'classroom-ready') setReady(true);
      if (event.data === 'classroom-error') setFailed(true);
    };
    window.addEventListener('message', receive);
    return () => window.removeEventListener('message', receive);
  }, []);
  useEffect(() => {
    if (ready) return;
    const timer = setTimeout(() => setFailed(true), 15000);
    return () => clearTimeout(timer);
  }, [ready]);
  useEffect(() => {
    if (ready) frame.current?.contentWindow?.postMessage(JSON.parse(payload), '*');
  }, [payload, ready]);
  if (failed)
    return (
      <View style={styles.fill}>
        <ClassroomCanvas {...props} />
        <Text variant="12-regular" color="textSub">
          3D 지도를 불러오지 못해 2D 지도로 표시합니다.
        </Text>
      </View>
    );
  return (
    <View style={styles.fill}>
      {createElement('iframe', {
        ref: frame,
        title: '실시간 3D 강의실 지도',
        srcDoc: document.html,
        sandbox: 'allow-scripts',
        style: { width: '100%', height: '100%', border: 0, flex: 1 },
        onError: () => setFailed(true),
      })}
      {!ready ? (
        <View pointerEvents="none" style={styles.loading}>
          <Text variant="13-regular">3D 지도를 불러오는 중…</Text>
        </View>
      ) : null}
    </View>
  );
}
const styles = StyleSheet.create({
  fill: { flex: 1 },
  loading: { position: 'absolute', top: '45%', alignSelf: 'center' },
});
