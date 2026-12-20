import type { BottomTabScreenProps } from '@react-navigation/bottom-tabs';
import { useFocusEffect } from '@react-navigation/native';
import type { CompositeScreenProps } from '@react-navigation/native';
import type { NativeStackScreenProps } from '@react-navigation/native-stack';
import type { ImageSource } from 'expo-image';
import { useCallback, useState } from 'react';
import { ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { deleteNotification, MAX_KEPT_NOTIFICATIONS } from '@/api/notifications';
import type { AppNotification, NotificationType } from '@/api/types';
import { AlertCard, FilterChip, Header, Icon, Text } from '@/components';
import { useNotifications } from '@/hooks/useNotifications';
import { usePullRefresh } from '@/hooks/usePullRefresh';
import { icons } from '@/icons';
import type { RootParams, TabParams } from '@/navigation';
import { colors, space } from '@/theme';
import type { Tone } from '@/theme';
import { NOTIFICATION_TYPE_LABEL } from '@/utils/labels';

import { SwipeToDelete } from './alerts/SwipeToDelete';

const FILTERS: { key: 'all' | NotificationType; label: string }[] = [
  { key: 'all', label: '전체' },
  ...(Object.keys(NOTIFICATION_TYPE_LABEL) as NotificationType[]).map((key) => ({
    key,
    label: NOTIFICATION_TYPE_LABEL[key],
  })),
];

const TYPE_ICON: Record<NotificationType, { icon: ImageSource; tone: Tone }> = {
  robotError: { icon: icons.alertTriangleRed, tone: 'error' },
  unpickable: { icon: icons.hand, tone: 'error' },
  lowBattery: { icon: icons.alertTriangleRed, tone: 'error' },
  patrol: { icon: icons.route, tone: 'warn' },
  missedPoint: { icon: icons.mapPin, tone: 'warn' },
  robotAssignment: { icon: icons.bot, tone: 'brand' },
  dailyReport: { icon: icons.chartBrand, tone: 'brand' },
  other: { icon: icons.bot, tone: 'neutral' },
};

/** 알림 한 줄. 누르면 알림 상세(A-06)로 가요. 왼쪽으로 밀면 지워요 (확인하지 않은 알림도). */
function Item({
  a,
  onRead,
  onDelete,
}: {
  a: AppNotification;
  onRead: (a: AppNotification) => void;
  onDelete: (a: AppNotification) => void;
}) {
  const k = TYPE_ICON[a.type];
  const meta = a.note ? `${a.time} · ${a.note}` : a.time;
  return (
    <SwipeToDelete onDelete={() => onDelete(a)} accessibilityLabel={a.title}>
      <AlertCard
        icon={k.icon}
        tone={k.tone}
        title={a.title}
        body={a.place}
        meta={meta}
        unread={a.status === 'new'}
        onPress={() => onRead(a)}
      />
    </SwipeToDelete>
  );
}

type Props = CompositeScreenProps<BottomTabScreenProps<TabParams, 'Alerts'>, NativeStackScreenProps<RootParams>>;

export function AlertsScreen({ navigation }: Props) {
  const [filter, setFilter] = useState<(typeof FILTERS)[number]['key']>('all');
  const { data: list = [], loading, reload, refresh } = useNotifications(filter === 'all' ? undefined : filter);
  const refreshControl = usePullRefresh(refresh);
  const [readError, setReadError] = useState<string>();
  // 알림 상세에서 확인 · 조치 완료를 누르면 읽음으로 바뀌어요. 돌아오면 목록을 다시 불러와요.
  useFocusEffect(useCallback(() => reload(), [reload]));
  const markRead = (a: AppNotification) => {
    setReadError(undefined);
    navigation.navigate('AlertDetail', { id: a.id });
  };
  // 지운 알림은 다시 불러오기 전에도 바로 목록에서 빼요
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  const remove = async (a: AppNotification) => {
    setRemoved((prev) => new Set(prev).add(a.id));
    await deleteNotification(a.id);
    reload();
  };
  const shown = list.filter((a) => !removed.has(a.id));
  const pinned = shown.filter((a) => a.pinned);
  const recent = shown.filter((a) => !a.pinned);
  const unreadCount = shown.filter((a) => a.status === 'new').length;
  const canSwipe = shown.length > 0;

  return (
    <SafeAreaView style={s.screen} edges={['top']}>
      <Header title="알림" onBack={() => navigation.navigate('Home')} />

      {/* 가로 필터 */}
      <View style={s.filterViewport}>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={s.filterContent}>
          {FILTERS.map((f) => (
            <FilterChip key={f.key} label={f.label} selected={filter === f.key} onPress={() => setFilter(f.key)} />
          ))}
        </ScrollView>
      </View>

      <ScrollView contentContainerStyle={s.content} refreshControl={refreshControl}>
        {pinned.length > 0 ? (
          <>
            <View style={s.pinnedLabel}>
              <Icon source={icons.pin} size={14} />
              <Text variant="12-semibold" color="error">
                먼저 확인해 주세요
              </Text>
            </View>
            {pinned.map((a) => (
              <Item key={a.id} a={a} onRead={markRead} onDelete={remove} />
            ))}
          </>
        ) : null}

        <View style={s.listTitle}>
          <Text variant="15-bold">최근 알림</Text>
          {unreadCount > 0 ? (
            <Text variant="12-regular" color="brandText">
              미확인 {unreadCount}개
            </Text>
          ) : null}
        </View>
        {readError ? (
          <Text variant="13-regular" color="error" accessibilityLiveRegion="polite">
            {readError}
          </Text>
        ) : null}
        {canSwipe ? (
          <Text variant="11-regular" color="textSub">
            최근 알림 {MAX_KEPT_NOTIFICATIONS}개까지 보여요 · 왼쪽으로 밀어서 지울 수 있어요
          </Text>
        ) : null}
        {recent.map((a) => (
          <Item key={a.id} a={a} onRead={markRead} onDelete={remove} />
        ))}
        {/* 빈 안내는 불러오기가 끝난 뒤에만 보여 줘요 (불러오는 중에 깜빡이지 않게) */}
        {!loading && recent.length === 0 ? (
          <Text variant="13-regular" color="textSub" style={s.empty}>
            해당하는 알림이 없어요
          </Text>
        ) : null}
      </ScrollView>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  filterViewport: { backgroundColor: colors.card, height: 68 },
  filterContent: { paddingHorizontal: space[16], paddingVertical: space[12], gap: space[8] },
  content: { paddingHorizontal: space[24], paddingTop: space[20], paddingBottom: space[24], gap: space[12] },
  pinnedLabel: { flexDirection: 'row', alignItems: 'center', gap: 6 },
  listTitle: { flexDirection: 'row', justifyContent: 'space-between', paddingTop: space[8], paddingBottom: 2 },
  empty: { textAlign: 'center', paddingVertical: space[32] },
});
