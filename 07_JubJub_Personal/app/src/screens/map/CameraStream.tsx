import { StyleSheet } from 'react-native';
import { WebView } from 'react-native-webview';

import { colors } from '@/theme';

export type CameraStreamProps = { url: string; onError: () => void };

/** MJPEG는 video 대신 브라우저의 이미지 스트림으로 재생해요. */
export function CameraStream({ url, onError }: CameraStreamProps) {
  const escaped = url.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
  return (
    <WebView
      source={{
        html: `<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><style>html,body{margin:0;height:100%;background:${colors.bgPhoto};display:flex;align-items:center;justify-content:center}img{width:100%;height:100%;object-fit:contain}</style><img alt="로봇 실시간 영상" src="${escaped}" onerror="window.ReactNativeWebView.postMessage('camera-error')">`,
      }}
      style={s.stream}
      originWhitelist={['about:blank']}
      onShouldStartLoadWithRequest={(request) => request.url === 'about:blank'}
      mixedContentMode="always"
      scrollEnabled={false}
      onMessage={(event) => {
        if (event.nativeEvent.data === 'camera-error') onError();
      }}
      onError={onError}
      onHttpError={onError}
      onContentProcessDidTerminate={onError}
    />
  );
}
const s = StyleSheet.create({ stream: { flex: 1, backgroundColor: colors.bgPhoto } });
