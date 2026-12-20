// 경고 창. 웹에서는 react-native Alert가 뜨지 않아서 브라우저 alert를 써요.
import { Alert, Platform } from 'react-native';

export function showAlert(title: string, message?: string) {
  if (Platform.OS === 'web') {
    const webAlert = (globalThis as { alert?: (text: string) => void }).alert;
    webAlert?.(message ? `${title}\n${message}` : title);
    return;
  }
  Alert.alert(title, message);
}
