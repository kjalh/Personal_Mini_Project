export type CameraImageBuffer = {
  front: 0 | 1;
  slots: [string | null, string | null];
  latest: string | null;
};

/** Native Image reports source.uri; RN Web forwards a DOM image load event. */
export function loadedImageUri(event: unknown): string | null {
  if (!event || typeof event !== 'object' || !('nativeEvent' in event)) return null;
  const nativeEvent = event.nativeEvent;
  if (!nativeEvent || typeof nativeEvent !== 'object') return null;
  const source = 'source' in nativeEvent ? nativeEvent.source : null;
  if (source && typeof source === 'object' && 'uri' in source && typeof source.uri === 'string') return source.uri;
  const target = 'target' in nativeEvent ? nativeEvent.target : null;
  if (!target || typeof target !== 'object') return null;
  if ('currentSrc' in target && typeof target.currentSrc === 'string' && target.currentSrc) return target.currentSrc;
  return 'src' in target && typeof target.src === 'string' ? target.src : null;
}

/** Image must be keyed by its request URI: Web clears event.target after dispatch. */
export function canPresentImage(
  buffer: CameraImageBuffer,
  slot: 0 | 1,
  requestedUri: string | null,
  loadedUri: string | null,
) {
  return (
    requestedUri !== null &&
    (loadedUri === null || loadedUri === requestedUri) &&
    buffer.latest === requestedUri &&
    buffer.slots[slot] === requestedUri
  );
}
