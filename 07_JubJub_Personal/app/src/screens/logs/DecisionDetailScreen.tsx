import type { NativeStackScreenProps } from '@react-navigation/native-stack';
import { ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { Button, Header, Text } from '@/components';
import { useDecisionDetail } from '@/hooks/useDecisions';
import { usePullRefresh } from '@/hooks/usePullRefresh';
import type { RootParams } from '@/navigation';
import { colors, layout, radius, space } from '@/theme';
import { DECISION_STATUS_LABEL, DECISION_TYPE_LABEL } from '@/utils/labels';

import { DecisionSteps } from './DecisionSteps';

type Props = NativeStackScreenProps<RootParams, 'DecisionDetail'>;

export function DecisionDetailScreen({ navigation, route }: Props) {
  const { data: log, error, reload, refresh } = useDecisionDetail(route.params.id);
  const refreshControl = usePullRefresh(refresh);
  return (
    <SafeAreaView style={s.screen} edges={['top']}>
      <Header title="판단 로그 상세" onBack={() => navigation.goBack()} />
      <ScrollView contentContainerStyle={s.content} refreshControl={refreshControl}>
        {error ? (
          <View style={s.card}>
            <Text color="error">{error.message}</Text>
            <Button label="다시 불러오기" onPress={reload} />
          </View>
        ) : !log ? (
          <Text color="textSub">판단 기록을 불러오고 있어요…</Text>
        ) : (
          <>
            <View style={s.card}>
              <Text variant="12-semibold" color="brandText">
                {DECISION_TYPE_LABEL[log.type]} · {DECISION_STATUS_LABEL[log.status]}
              </Text>
              <Text variant="12-regular" color="textSub">
                {new Date(log.startedAt).toLocaleDateString('ko-KR', { timeZone: 'Asia/Seoul' })} {log.time}
              </Text>
              <Text variant="22-bold">{log.title}</Text>
              {log.status === 'running' ? <Text color="textSub">새 판단 단계가 기록되면 자동으로 갱신해요</Text> : null}
            </View>
            <Text variant="17-bold">판단 과정</Text>
            {log.steps.length ? (
              <DecisionSteps steps={log.steps} />
            ) : (
              <Text color="textSub">아직 기록된 판단 단계가 없어요</Text>
            )}
          </>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  content: { padding: layout.screenPadding, gap: space[16], paddingBottom: space[32] },
  card: { padding: space[16], gap: space[8], borderRadius: radius[16], backgroundColor: colors.card },
});
