// A-01 홈 - 순찰 멈추기 · 지금 순찰 시작 · 그 자리에서 멈추기 · 멈춘 뒤 다시 시작 / 돌아가기 / 위치 초기화 (로봇 상태 카드 안)
import { useState } from 'react';
import type { ReactNode } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import type { HomeRobotStatus, RobotState } from '@/api/types';
import { Icon, Text } from '@/components';
import { useRobotControl } from '@/hooks/useRobotControl';
import { icons } from '@/icons';
import { colors, space } from '@/theme';

import { PoseResetSheet } from './PoseResetSheet';
import { StopPatrolSheet } from './StopPatrolSheet';

/** 순찰 중인 상태: 멈추기 버튼을 보여요 */
const PATROLLING = new Set<RobotState>(['patrolling', 'picking', 'toStation']);

/** 흰 막대 두 개로 그린 일시 정지 아이콘 (시안 pause) */
function PauseIcon() {
  return (
    <View style={s.pause}>
      <View style={s.pauseBar} />
      <View style={s.pauseBar} />
    </View>
  );
}

function CardButton({
  label,
  busyLabel,
  white,
  icon,
  disabled,
  onPress,
  accessibilityLabel,
}: {
  label: string;
  busyLabel?: string;
  white?: boolean;
  icon?: ReactNode;
  disabled: boolean;
  onPress: () => void;
  accessibilityLabel: string;
}) {
  return (
    <Pressable
      style={[s.button, white ? s.white : s.glass]}
      onPress={onPress}
      disabled={disabled}
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel}
      accessibilityState={{ disabled }}
    >
      {icon}
      <Text variant="15-bold" color={white ? 'brandText' : 'card'}>
        {busyLabel ?? label}
      </Text>
    </Pressable>
  );
}

/**
 * 순찰 중이면 "순찰 멈추기"(확인 시트), 대기 중이면 "지금 순찰 시작", 돌아가는 중이면 "그 자리에서 멈추기"를 보여요.
 * 멈춘(paused) 로봇은 "순찰 다시 시작 · 분리수거장으로 돌아가기 · 위치 초기화"를,
 * 오류로 멈춘 로봇은 사람이 옮긴 뒤 누를 "위치 초기화"를 보여요. 그 밖의 상태(비우는 중 · 연결 끊김)에서는 숨겨요.
 */
export function PatrolControl({ robot, onChanged }: { robot: HomeRobotStatus; onChanged: () => void }) {
  const control = useRobotControl(robot.id, onChanged);
  const [confirm, setConfirm] = useState(false);
  const [resetting, setResetting] = useState(false);
  const patrolling = PATROLLING.has(robot.state);
  const returning = robot.state === 'returning';
  const idle = robot.state === 'idle';
  const paused = robot.state === 'paused';
  const error = robot.state === 'error';
  if (!patrolling && !returning && !idle && !paused && !error) return null;
  const sending = control.busy && !confirm && !resetting ? '보내는 중…' : undefined;

  return (
    <View style={s.wrap}>
      {idle ? (
        <CardButton
          white
          icon={<Icon source={icons.playBrand} size={16} />}
          label="지금 순찰 시작"
          busyLabel={sending}
          disabled={control.busy}
          onPress={control.start}
          accessibilityLabel={`${robot.name} 지금 순찰 시작`}
        />
      ) : null}
      {patrolling || returning ? (
        <CardButton
          icon={<PauseIcon />}
          label={patrolling ? '순찰 멈추기' : '그 자리에서 멈추기'}
          busyLabel={sending}
          disabled={control.busy}
          onPress={() => (patrolling ? setConfirm(true) : control.stop())}
          accessibilityLabel={patrolling ? `${robot.name} 순찰 멈추기` : `${robot.name} 그 자리에서 멈추기`}
        />
      ) : null}
      {paused ? (
        <>
          <CardButton
            white
            icon={<Icon source={icons.playBrand} size={16} />}
            label={control.busy && !resetting ? '보내는 중…' : '순찰 다시 시작'}
            disabled={control.busy}
            onPress={control.resume}
            accessibilityLabel={`${robot.name} 순찰 다시 시작`}
          />
          <View style={s.row}>
            <View style={s.half}>
              <CardButton
                label="분리수거장으로"
                disabled={control.busy}
                onPress={control.returnHome}
                accessibilityLabel={`${robot.name} 순찰 끝내고 분리수거장으로 돌아가기`}
              />
            </View>
            <View style={s.half}>
              <CardButton
                label="위치 초기화"
                disabled={control.busy}
                onPress={() => setResetting(true)}
                accessibilityLabel={`${robot.name} 옮긴 뒤 위치 초기화`}
              />
            </View>
          </View>
        </>
      ) : null}
      {error ? (
        <CardButton
          label="분리수거장에 옮겼어요 · 위치 초기화"
          disabled={control.busy}
          onPress={() => setResetting(true)}
          accessibilityLabel={`${robot.name} 옮긴 뒤 위치 초기화`}
        />
      ) : null}
      {control.message ? (
        <Text variant="11-regular" color="card" accessibilityLiveRegion="polite">
          {control.message}
        </Text>
      ) : null}

      <StopPatrolSheet
        visible={confirm}
        robotName={robot.name}
        activity={robot.activity}
        sending={control.busy}
        onClose={() => setConfirm(false)}
        onStop={async (mode) => {
          await (mode === 'return' ? control.stopAndReturn() : control.stop());
          setConfirm(false);
        }}
      />
      <PoseResetSheet
        visible={resetting}
        robotName={robot.name}
        sending={control.busy}
        onClose={() => setResetting(false)}
        onReset={async () => {
          await control.resetPose();
          setResetting(false);
        }}
      />
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { gap: space[8] },
  row: { flexDirection: 'row', gap: space[8] },
  half: { flex: 1 },
  button: {
    height: 44,
    borderRadius: 12,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: space[8],
  },
  white: { backgroundColor: colors.card },
  glass: { backgroundColor: colors.onBrandSoft },
  pause: { width: 16, height: 16, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 2 },
  pauseBar: { width: 4, height: 12, borderRadius: 1.5, backgroundColor: colors.card },
});
