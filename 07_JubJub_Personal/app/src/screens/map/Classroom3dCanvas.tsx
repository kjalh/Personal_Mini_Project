import { useEffect, useRef, useState } from 'react';
import type { ComponentProps } from 'react';
import { StyleSheet, View } from 'react-native';
import { WebView } from 'react-native-webview';

import { Text } from '@/components';
import document from '@/generated/classroom3dDocument.json';
import { classroom3dPayload } from '@/utils/classroom3d';

import { ClassroomCanvas } from './ClassroomCanvas';

export type Props = ComponentProps<typeof ClassroomCanvas>;
const source = { html: document.html, baseUrl: 'https://classroom.local' };
export function Classroom3dCanvas(props: Props) {
  const ref = useRef<WebView<object>>(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const payload = JSON.stringify(classroom3dPayload(props));
  useEffect(() => {
    if (ready) return;
    const timer = setTimeout(() => setFailed(true), 15000);
    return () => clearTimeout(timer);
  }, [ready]);
  useEffect(() => {
    if (ready && !failed)
      ref.current?.injectJavaScript(
        `window.__classroomLive=${payload};window.updateClassroomLive?.(window.__classroomLive);true;`,
      );
  }, [payload, ready, failed]);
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
      <WebView<object>
        ref={ref}
        source={source}
        style={styles.fill}
        javaScriptEnabled
        scrollEnabled={false}
        originWhitelist={['https://classroom.local', 'about:blank']}
        onShouldStartLoadWithRequest={(request) =>
          request.url === 'about:blank' ||
          request.url === source.baseUrl ||
          request.url.startsWith(source.baseUrl + '/')
        }
        onMessage={(event) => {
          if (event.nativeEvent.data === 'classroom-ready') setReady(true);
          if (event.nativeEvent.data === 'classroom-error') setFailed(true);
        }}
        onError={() => setFailed(true)}
        onContentProcessDidTerminate={() => setFailed(true)}
      />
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
