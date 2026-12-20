type Axis = { source: number[]; target: number[] };
export type ImageRegistration = { width: number; height: number; x: Axis; y: Axis };

function interpolate(axis: Axis, value: number) {
  const last = axis.source.length - 2;
  const next = axis.source.findIndex((edge, index) => index > 0 && value <= edge);
  const i = next === -1 ? last : Math.max(0, next - 1);
  const ratio = (value - axis.source[i]) / (axis.source[i + 1] - axis.source[i]);
  return axis.target[i] + ratio * (axis.target[i + 1] - axis.target[i]);
}

export function registeredImagePoint(registration: ImageRegistration, point: { x: number; y: number }) {
  return { x: interpolate(registration.x, point.x), y: interpolate(registration.y, point.y) };
}

/** 원본을 다시 그리지 않고, 경계를 공유하는 구간을 표시할 때만 변환해요. */
export function registeredImageTiles(registration: ImageRegistration) {
  return registration.y.source.slice(0, -1).flatMap((sy, row) =>
    registration.x.source.slice(0, -1).map((sx, col) => ({
      id: `${row}:${col}`,
      sx,
      sy,
      sw: registration.x.source[col + 1] - sx,
      sh: registration.y.source[row + 1] - sy,
      x: registration.x.target[col],
      y: registration.y.target[row],
      width: registration.x.target[col + 1] - registration.x.target[col],
      height: registration.y.target[row + 1] - registration.y.target[row],
    })),
  );
}
