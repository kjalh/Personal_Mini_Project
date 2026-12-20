export type MapViewport = { scale: number; x: number; y: number };
export type TouchFrame = { x: number; y: number; distance: number };
export const initialViewport: MapViewport = { scale: 1, x: 0, y: 0 };

export function moveViewport(
  start: MapViewport,
  from: TouchFrame,
  to: TouchFrame,
  box: { width: number; height: number },
): MapViewport {
  const scale = Math.max(1, Math.min(3, start.scale * (from.distance > 0 ? to.distance / from.distance : 1)));
  const ratio = scale / start.scale;
  return {
    scale,
    x: Math.max(
      (-box.width * scale) / 2,
      Math.min((box.width * scale) / 2, to.x - box.width / 2 - (from.x - box.width / 2 - start.x) * ratio),
    ),
    y: Math.max(
      (-box.height * scale) / 2,
      Math.min((box.height * scale) / 2, to.y - box.height / 2 - (from.y - box.height / 2 - start.y) * ratio),
    ),
  };
}
