import { useState } from 'react';

import { resetPose, resumePatrol, returnPatrol, startPatrol, stopPatrol } from '@/api/robotProtocol';
import type { RobotCommandResult } from '@/api/robotProtocol';

/** 로봇이 명령을 거절한 이유 (로봇-서버 문서 4-2 · 4-7) → 화면 문구 */
const REASON_TEXT: Record<string, string> = {
  moving: '로봇이 움직이는 중이에요. 먼저 멈춰 주세요',
  not_working: '진행 중인 순찰이 없어요',
  not_paused: '로봇이 멈춘 상태가 아니에요',
  localization_failed: '위치를 잡지 못했어요. 로봇을 분리수거장에 놓았는지 확인해 주세요',
  arm_inspection_required: '팔 점검 오류가 남아 있어요. 집게와 주변을 확인한 뒤 로봇을 다시 시작해 주세요',
  motion_stop_pending: '로봇의 정지를 확인하고 있어요. 잠시 후 다시 시도해 주세요',
  previous_patrol_pending: '이전 순찰이 아직 종료되지 않았어요. 로봇의 정지 상태를 확인해 주세요',
  pose_reset_unavailable: '로봇의 위치 초기화 기능에 연결하지 못했어요',
  shutting_down: '로봇 프로그램이 꺼지는 중이에요',
  no_active_patrol: '진행 중인 순찰이 없어요',
};

const rejected = (result: RobotCommandResult, fallback: string) =>
  (result.reason && REASON_TEXT[result.reason]) ?? fallback;

type Command = 'start' | 'stop' | 'resume' | 'return' | 'stopAndReturn' | 'resetPose';

const DONE: Record<Command, string> = {
  start: '순찰 시작 명령을 보냈어요',
  stop: '그 자리에 멈췄어요',
  resume: '순찰을 다시 시작했어요',
  return: '분리수거장으로 돌아가고 있어요',
  stopAndReturn: '분리수거장으로 돌아가고 있어요',
  resetPose: '위치를 다시 잡았어요. 다음 순찰을 기다려요',
};

const FAILED: Record<Command, string> = {
  start: '순찰을 시작하지 못했어요',
  stop: '순찰을 멈추지 못했어요. 로봇 상태를 확인해 주세요',
  resume: '순찰을 다시 시작하지 못했어요',
  return: '분리수거장으로 돌려보내지 못했어요',
  stopAndReturn: '분리수거장으로 돌려보내지 못했어요',
  resetPose: '위치를 다시 잡지 못했어요',
};

/** 명령 하나를 보내고 로봇이 수락했는지 돌려줘요. */
async function send(robotId: string, command: Command): Promise<RobotCommandResult> {
  switch (command) {
    case 'start':
      await startPatrol(robotId);
      return { taskId: null, accepted: true };
    case 'stop':
      return stopPatrol(robotId);
    case 'resume':
      return resumePatrol(robotId);
    case 'return':
      return returnPatrol(robotId);
    case 'resetPose':
      return resetPose(robotId);
    case 'stopAndReturn': {
      // 돌아가기는 멈춘 로봇에만 보낼 수 있어서, 먼저 멈춘 뒤 이어서 보내요.
      const stopped = await stopPatrol(robotId);
      return stopped.accepted ? returnPatrol(robotId) : stopped;
    }
  }
}

/**
 * 로봇 순찰 제어 (POST /robots/{id}/patrol/start · stop · resume · return, /pose/reset).
 * 끝나면 onChanged로 상태를 다시 불러와요.
 */
export function useRobotControl(robotId: string, onChanged: () => void) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const run = async (command: Command) => {
    if (busy) return false;
    setBusy(true);
    setMessage('');
    let accepted = false;
    try {
      const result = await send(robotId, command);
      accepted = result.accepted;
      setMessage(accepted ? DONE[command] : rejected(result, FAILED[command]));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : '명령을 보내지 못했어요');
    } finally {
      setBusy(false);
      onChanged();
    }
    return accepted;
  };
  return {
    busy,
    message,
    start: () => run('start'),
    stop: () => run('stop'),
    resume: () => run('resume'),
    returnHome: () => run('return'),
    stopAndReturn: () => run('stopAndReturn'),
    resetPose: () => run('resetPose'),
  };
}
