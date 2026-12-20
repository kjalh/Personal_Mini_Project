export type MapPullSequence = { active: boolean; multiTouch: boolean };

export function trackMapPull(sequence: MapPullSequence, touches: number) {
  if (touches === 0) {
    sequence.active = false;
    return;
  }
  if (!sequence.active) {
    sequence.active = true;
    sequence.multiTouch = false;
  }
  if (touches > 1) sequence.multiTouch = true;
}

export function captureMapPull(
  gesture: { dx: number; dy: number; numberActiveTouches: number },
  sequence?: MapPullSequence,
) {
  return (
    !sequence?.multiTouch &&
    gesture.numberActiveTouches === 1 &&
    gesture.dy > 18 &&
    gesture.dy > Math.abs(gesture.dx) * 1.5
  );
}

export function releasedMapPull(dy: number, sequence?: MapPullSequence) {
  return !sequence?.multiTouch && dy >= 72;
}
