// 로봇 통신 DB를 사용하는 실제 조회·제어 API예요.
import { API_URL, request } from './client';
import type { AssignedRobot } from './types';

export type RobotTask = {
  id: string;
  robotId: string;
  parkId: string;
  taskType: 'patrol' | 'station_move';
  routeId: string | null;
  trigger: 'request' | 'schedule' | null;
  startedAt: string;
  endedAt: string | null;
  result: 'completed' | 'stopped' | 'aborted' | 'missed' | null;
  accepted?: boolean;
  reason?: string | null;
};
export type Detection = {
  id: string;
  robotId: string;
  taskId: string;
  clientDetectionId: string;
  material: 'plastic' | 'can' | 'glass' | 'general';
  confidence: number;
  lat: number;
  lng: number;
  detectedAt: string;
  pickupResult: 'collected' | 'failed' | null;
  pickupFailReason: string | null;
};

const robotPath = (id: string) => `/robots/${encodeURIComponent(id)}`;
function live<T>(path: string, method = 'GET'): Promise<T> {
  if (!API_URL) return Promise.reject(new Error('실제 서버에 연결한 뒤 사용할 수 있어요'));
  return request<T>(path, { method });
}
export const getRobotState = (id: string) =>
  live<AssignedRobot & { currentTaskId: string | null; processedPoints: number }>(`${robotPath(id)}/state`);
/** 순찰 중 경로의 점 하나. 지도 좌표(x, y)와 위경도를 둘 다 받아요. 기준점이 없으면 위경도는 null이에요. */
export type LivePathPoint = { x: number; y: number; latitude: number | null; longitude: number | null };
/** route: 전체 순찰 경로, trail: 지나간 경로, plan: /plan의 최신 Nav2 경로. 예전 서버에는 plan이 없어요. */
export type LivePath = {
  taskId: string | null;
  route: LivePathPoint[];
  trail: LivePathPoint[];
  plan?: LivePathPoint[];
};
/** GET /robots/{id}/live-path: 로봇이 보낸 최신 경로 (서버 메모리) */
export const getLivePath = (id: string) => live<LivePath>(`${robotPath(id)}/live-path`);
/** 로봇의 MJPEG 영상 주소. API 인증은 request가 담당해요. */
export const getCameraUrl = (id: string) => live<{ url: string }>(`${robotPath(id)}/camera-url`);
/** 최근 순서로 limit개 (서버 최대 100) */
export const getRobotTasks = (id: string, limit = 20, offset = 0) =>
  live<RobotTask[]>(`${robotPath(id)}/tasks?limit=${limit}&offset=${offset}`);
export const getDetections = (id: string, limit = 20, offset = 0) =>
  live<Detection[]>(`${robotPath(id)}/detections?limit=${limit}&offset=${offset}`);

/** 로봇이 보낸 오류 코드 (server/app/schemas/robot_protocol.py ErrorInput) */
export type RobotErrorCode =
  'path_blocked' | 'pick_failed_repeatedly' | 'low_battery' | 'return_failed' | 'device_failure';
export type RobotErrorRecord = {
  id: string;
  taskId: string | null;
  code: RobotErrorCode;
  action: string;
  detail: string | null;
  lat: number | null;
  lng: number | null;
  occurredAt: string;
};
export const getRobotErrors = (id: string, limit = 20, offset = 0) =>
  live<RobotErrorRecord[]>(`${robotPath(id)}/errors?limit=${limit}&offset=${offset}`);
/** 순찰 한 번에서 지점마다 도착 · 건너뜀 기록 (GET /robots/{id}/tasks/{taskId}/points) */
export type RobotTaskPoint = {
  id: string;
  taskId: string;
  pointId: string;
  seq: number; // 순찰 안에서 몇 번째 지점인지 (0부터)
  result: 'arrived' | 'skipped';
  reason: string | null; // 건너뛴 이유 (skipped일 때만)
  occurredAt: string;
};
export const getTaskPoints = (id: string, taskId: string) =>
  live<RobotTaskPoint[]>(`${robotPath(id)}/tasks/${encodeURIComponent(taskId)}/points`);
export const startPatrol = (id: string) => live<RobotTask>(`${robotPath(id)}/patrol/start`, 'POST');
/** 중지·재개·복귀·위치 초기화 응답. 로봇이 거절하면 accepted가 false이고 reason에 로봇이 보낸 이유가 와요. */
export type RobotCommandResult = { taskId: string | null; accepted: boolean; reason?: string | null };
/** 그 자리에서 멈춰요 (상태 paused). 이후 재개 · 복귀 · 위치 초기화 중 하나를 골라요. */
export const stopPatrol = (id: string) => live<RobotCommandResult>(`${robotPath(id)}/patrol/stop`, 'POST');
/** 멈춘 순찰을 남은 지점부터 이어서 돌아요. */
export const resumePatrol = (id: string) => live<RobotCommandResult>(`${robotPath(id)}/patrol/resume`, 'POST');
/** 멈춘 순찰을 끝내고 분리수거장으로 돌아가요. */
export const returnPatrol = (id: string) => live<RobotCommandResult>(`${robotPath(id)}/patrol/return`, 'POST');
/** 사람이 분리수거장으로 옮긴 로봇이 그 위치를 다시 잡아요. 멈춘 순찰은 끝나요. */
export const resetPose = (id: string) => live<RobotCommandResult>(`${robotPath(id)}/pose/reset`, 'POST');
export const getDetectionPhoto = (id: string) =>
  live<{ url: string; expiresIn: number }>(`/detections/${encodeURIComponent(id)}/photo`);

export type DebugDetection = {
  class_id: number;
  class_name: string;
  confidence: number;
  bbox: [number, number, number, number];
  has_depth: boolean;
  depth_m: number;
};

export type DebugTrack = {
  last_seen?: { sec: number; nanosec: number };
  track_id: number;
  class_id: number;
  class_name: string;
  confidence: number;
  bbox: [number, number, number, number];
  depth_m: number;
  depth_sample_ratio: number;
  observed: boolean;
  position: { x: number; y: number; z: number };
};

export type DebugTelemetry = {
  battery_voltage?: number | null;
  lidar_healthy?: boolean | null;
  servo_ready?: boolean | null;
  motion_block_reason?: string | null;
};

export type DebugFrame = {
  occurred_at?: string;
  stamp: { sec: number; nanosec: number };
  frame_id: string;
  image_frame_id: string;
  image_width?: number | null;
  image_height?: number | null;
  jpeg: string;
  active_track_id?: number | null;
  tracks: DebugTrack[];
  detections?: DebugDetection[] | null;
  robot_state?: string | null;
  phase?: string | null;
  phase_detail?: string | null;
  telemetry?: DebugTelemetry | null;
};

export type DebugFrameSnapshot = {
  robot_id: number;
  frame: DebugFrame | null;
};

export const getDebugFrame = (id: string) => live<DebugFrameSnapshot>(`${robotPath(id)}/debug-frame`);
