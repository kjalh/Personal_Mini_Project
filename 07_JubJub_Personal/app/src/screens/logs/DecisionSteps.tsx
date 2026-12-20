import { StyleSheet, View } from 'react-native';

import type { DecisionStep } from '@/api/types';
import { Text } from '@/components';
import { colors, radius, space } from '@/theme';

/** 서버가 기록한 단계와 근거를 순서대로 보여줘요. 임의의 설명을 덧붙이지 않아요. */
export function DecisionSteps({ steps }: { steps: DecisionStep[] }) {
  return steps.map((step) => (
    <View key={step.seq} style={s.card}>
      <Text variant="15-bold">
        {step.seq + 1}. {step.title}
      </Text>
      {step.reason ? <Text variant="13-regular">{step.reason}</Text> : null}
      {step.tool ? (
        <Text variant="12-regular" color="textSub">
          사용한 도구: {step.tool}
        </Text>
      ) : null}
      {Object.keys(step.input).length ? (
        <View style={s.data}>
          <Text variant="12-semibold">확인한 정보</Text>
          <Text variant="12-regular" color="textSub" selectable>
            {JSON.stringify(step.input, null, 2)}
          </Text>
        </View>
      ) : null}
      {Object.keys(step.output).length ? (
        <View style={s.data}>
          <Text variant="12-semibold">결과</Text>
          <Text variant="12-regular" color="textSub" selectable>
            {JSON.stringify(step.output, null, 2)}
          </Text>
        </View>
      ) : null}
    </View>
  ));
}

const s = StyleSheet.create({
  card: { padding: space[16], gap: space[8], borderRadius: radius[16], backgroundColor: colors.card },
  data: { gap: space[4] },
});
