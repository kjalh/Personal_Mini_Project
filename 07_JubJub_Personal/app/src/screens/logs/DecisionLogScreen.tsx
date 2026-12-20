import { useFocusEffect } from '@react-navigation/native';
import type { NativeStackScreenProps } from '@react-navigation/native-stack';
import { useCallback, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import type { DecisionType } from '@/api/types';
import { Button, FilterChip, Header, Text } from '@/components';
import { useDecisions } from '@/hooks/useDecisions';
import { usePullRefresh } from '@/hooks/usePullRefresh';
import type { RootParams } from '@/navigation';
import { colors, layout, radius, space } from '@/theme';
import { DECISION_STATUS_LABEL, DECISION_TYPE_LABEL } from '@/utils/labels';

type Props = NativeStackScreenProps<RootParams, 'DecisionLog'>;
type Filter = 'all' | DecisionType;
const FILTERS: { key: Filter; label: string }[] = [
  { key: 'all', label: '전체' },
  ...Object.entries(DECISION_TYPE_LABEL).map(([key, label]) => ({ key: key as DecisionType, label })),
];

export function DecisionLogScreen({ navigation }: Props) {
  const [filter, setFilter] = useState<Filter>('all');
  const {
    data: logs,
    loading,
    error,
    reload,
    refresh,
  } = useDecisions({
    type: filter === 'all' ? undefined : filter,
    limit: 100,
  });
  const refreshControl = usePullRefresh(refresh);
  useFocusEffect(useCallback(() => reload(), [reload]));
  return (
    <SafeAreaView style={s.screen} edges={['top']}>
      <Header title="판단 로그" onBack={() => navigation.goBack()} />
      <View>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={s.filters}>
          {FILTERS.map((item) => (
            <FilterChip
              key={item.key}
              label={item.label}
              selected={filter === item.key}
              onPress={() => setFilter(item.key)}
            />
          ))}
        </ScrollView>
      </View>
      <ScrollView contentContainerStyle={s.content} refreshControl={refreshControl}>
        <Text variant="12-regular" color="textSub">
          최근 기록부터 최대 100개를 보여줘요
        </Text>
        {error ? (
          <View style={s.card}>
            <Text color="error">{error.message}</Text>
            <Button label="다시 불러오기" onPress={reload} />
          </View>
        ) : !logs && loading ? (
          <Text color="textSub">판단 기록을 불러오고 있어요…</Text>
        ) : logs?.length === 0 ? (
          <Text color="textSub">아직 해당하는 판단 기록이 없어요</Text>
        ) : (
          logs?.map((log) => (
            <Pressable
              key={log.id}
              style={s.card}
              accessibilityRole="button"
              accessibilityLabel={log.title}
              onPress={() => navigation.navigate('DecisionDetail', { id: log.id })}
            >
              <Text variant="11-semibold" color="brandText">
                {DECISION_TYPE_LABEL[log.type]} · {DECISION_STATUS_LABEL[log.status]}
              </Text>
              <Text variant="12-regular" color="textSub">
                {new Date(log.startedAt).toLocaleDateString('ko-KR', { timeZone: 'Asia/Seoul' })} {log.time}
              </Text>
              <Text variant="15-bold">{log.title}</Text>
              {log.details.length ? (
                <Text variant="13-regular" color="textSub">
                  {log.details.join('\n')}
                </Text>
              ) : null}
            </Pressable>
          ))
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  filters: { paddingHorizontal: layout.screenPadding, paddingVertical: space[12], gap: space[8] },
  content: { padding: layout.screenPadding, gap: space[16], paddingBottom: space[32] },
  card: { padding: space[16], gap: space[8], borderRadius: radius[16], backgroundColor: colors.card },
});
