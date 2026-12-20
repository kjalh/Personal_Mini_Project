import Constants from 'expo-constants';
import * as Device from 'expo-device';
import { useEffect } from 'react';
import { AppState, Platform } from 'react-native';

import { observeAuthToken, USE_MOCK, request } from '@/api/client';
import { devicePushSession, disableDevicePush } from '@/api/devicePushSession';
import { createPushRefresh, registerDevicePush } from '@/utils/pushRegistration';

export function usePushNotifications() {
  useEffect(() => {
    // Expo Go에는 원격 푸시 모듈이 없으므로 불러오지도 않아요.
    if (USE_MOCK || Platform.OS === 'web' || !Device.isDevice || Constants.executionEnvironment === 'storeClient')
      return;
    let active = true;
    let session: string | null = null;
    let revision = 0;
    let removeTokenListener: (() => void) | undefined;
    const setup = async () => {
      const current = session;
      const generation = ++revision;
      if (!current) return;
      const notifications = await import('expo-notifications');
      // 앱을 보고 있을 때(포그라운드) 온 푸시는 배너 · 소리 · 알림 센터 모두 띄우지 않아요.
      // 알림 탭은 30초마다 목록을 다시 불러와서 앱 안에서는 그대로 보여요.
      // 앱이 백그라운드이거나 꺼져 있을 때는 이 설정과 관계없이 OS가 알림을 띄워요.
      notifications.setNotificationHandler({
        handleNotification: async () => ({
          shouldPlaySound: false,
          shouldSetBadge: false,
          shouldShowBanner: false,
          shouldShowList: false,
        }),
      });
      await registerDevicePush({
        supported: true,
        projectId: Constants.easConfig?.projectId ?? Constants.expoConfig?.extra?.eas?.projectId,
        active: () => active && generation === revision && current === session,
        prepareChannel: async () => {
          if (Platform.OS === 'android')
            await notifications.setNotificationChannelAsync('robot-alerts', {
              name: '로봇 알림',
              importance: notifications.AndroidImportance.HIGH,
              sound: 'default',
              vibrationPattern: [0, 250, 250, 250],
            });
        },
        permission: async () => {
          let p = await notifications.getPermissionsAsync();
          if (!p.granted && p.canAskAgain) p = await notifications.requestPermissionsAsync();
          if (!p.granted && devicePushSession.get()?.accessToken === current) await disableDevicePush();
          return p.granted;
        },
        token: async (projectId) => (await notifications.getExpoPushTokenAsync({ projectId })).data,
        save: async (token) => {
          await request('/push-tokens', {
            method: 'PUT',
            headers: { Authorization: `Bearer ${current}` },
            body: JSON.stringify({ token, platform: Platform.OS }),
          });
          if (current !== session) {
            await request('/push-tokens', {
              method: 'DELETE',
              headers: { Authorization: `Bearer ${current}` },
              body: JSON.stringify({ token }),
            });
            return;
          }
          if (active && current === session) devicePushSession.set({ token, accessToken: current });
        },
      });
    };
    const refresh = createPushRefresh(
      () => session,
      setup,
      () => console.warn('[push] 알림 등록 실패: 앱을 다시 열면 재시도합니다.'),
    );
    const unsubscribe = observeAuthToken((token) => {
      session = token;
      refresh();
    });
    const appState = AppState.addEventListener('change', (state) => {
      if (state === 'active') refresh();
    });
    void import('expo-notifications')
      .then((n) => {
        if (!active) return;
        const subscription = n.addPushTokenListener(refresh);
        removeTokenListener = () => subscription.remove();
      })
      .catch(() => {});
    return () => {
      active = false;
      revision++;
      unsubscribe();
      appState.remove();
      removeTokenListener?.();
    };
  }, []);
}
