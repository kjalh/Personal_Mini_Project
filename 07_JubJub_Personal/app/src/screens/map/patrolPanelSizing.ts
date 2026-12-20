export function panelSizes(available: number) {
  const max = Math.max(100, Math.min(480, available - 120, available * 0.72));
  const min = Math.min(112, max);
  return { min, initial: Math.min(max, Math.max(min, available * 0.4)), max };
}

type Sizes = ReturnType<typeof panelSizes>;

export function dragHeight(start: number, dy: number, sizes: Sizes) {
  return Math.max(sizes.min, Math.min(sizes.max, start - dy));
}

export function snapHeight(height: number, velocity: number, sizes: Sizes) {
  const stops = [sizes.min, sizes.initial, sizes.max];
  if (velocity > 0.5) return stops.filter((stop) => stop < height - 8).at(-1) ?? sizes.min;
  if (velocity < -0.5) return stops.find((stop) => stop > height + 8) ?? sizes.max;
  return stops.reduce((best, stop) => (Math.abs(stop - height) < Math.abs(best - height) ? stop : best));
}
