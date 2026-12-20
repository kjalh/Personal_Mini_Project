// 배터리 전압(V) → 잔량(%). 로봇은 전압만 보내서 화면에서 바꿔 보여 줘요. 앱(app/src/utils/battery.ts)과 같은 기준이에요.
// 3셀 리튬 배터리 기준: 12.6V(12600mV) 가득 = 100%, 9.6V(9600mV) = 0%. 그 사이는 직선으로 계산해요.

export const BATTERY_FULL_VOLTAGE = 12.6;
export const BATTERY_EMPTY_VOLTAGE = 9.6;

/** 전압을 0~100 정수 퍼센트로 바꿔요. 전압을 아직 못 받았으면 null이에요. */
export function batteryPercent(voltage: number | null | undefined): number | null {
  if (voltage == null || !Number.isFinite(voltage)) return null;
  const ratio = (voltage - BATTERY_EMPTY_VOLTAGE) / (BATTERY_FULL_VOLTAGE - BATTERY_EMPTY_VOLTAGE);
  return Math.round(Math.min(1, Math.max(0, ratio)) * 100);
}
