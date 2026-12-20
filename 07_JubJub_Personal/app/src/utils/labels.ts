// 서버 값(영문 코드) → 화면에 보여 줄 한국어 이름
import type { RobotErrorCode } from '@/api/robotProtocol';
import type { DecisionStatus, DecisionType, NotificationType, ProposalKind, Slot } from '@/api/types';

export const DECISION_TYPE_LABEL: Record<DecisionType, string> = {
  report: '일일 보고',
  reorder: '순찰 순서',
  proposal: '운영 개선 제안',
};

export const DECISION_STATUS_LABEL: Record<DecisionStatus, string> = {
  running: '진행 중',
  done: '완료',
  failed: '실패',
};

/** 로봇 오류 코드 (robot_errors.code) */
export const ROBOT_ERROR_LABEL: Record<RobotErrorCode, string> = {
  path_blocked: '길이 막혀 멈췄어요',
  pick_failed_repeatedly: '여러 번 줍지 못해 멈췄어요',
  low_battery: '배터리가 부족해 멈췄어요',
  return_failed: '분리수거장으로 돌아가지 못했어요',
  device_failure: '장치에 문제가 생겼어요',
};

const ERROR_CODE_PATTERN = new RegExp(`\\b(${Object.keys(ROBOT_ERROR_LABEL).join('|')})\\b`, 'g');

/** 글 안에 섞인 로봇 오류 코드를 한국어로 바꿔요. 예) 'path_blocked' → '길이 막혀 멈췄어요' */
export const localizeRobotErrors = (text: string) =>
  text.replace(ERROR_CODE_PATTERN, (code) => ROBOT_ERROR_LABEL[code as RobotErrorCode]);

export const SLOT_LABEL: Record<Slot, string> = {
  pet: '페트',
  can: '캔',
  paper: '종이',
  general: '일반',
};

export const NOTIFICATION_TYPE_LABEL: Record<NotificationType, string> = {
  robotError: '로봇 오류',
  unpickable: '집기 불가',
  lowBattery: '배터리 부족',
  patrol: '순찰',
  missedPoint: '지점 건너뜀',
  robotAssignment: '로봇 배정',
  dailyReport: '보고',
  other: '기타',
};

/** 적재율이 이 값 이상이면 주의 색으로 강조해요 (운영 설정 확장 전까지 고정값) */
export const SLOT_WARN_PERCENT = 80;

/** 운영 개선 제안 종류 (agent_proposals.kind) */
export const PROPOSAL_KIND_LABEL: Record<ProposalKind, string> = {
  check_point: '지점 확인',
  reorder_points: '순서 바꾸기',
  add_schedule: '시간표 추가',
};
