import type { DebugFrame } from '@/api/robotProtocol';

export type CameraBox = {
  bbox: [number, number, number, number];
  class_name: string;
  confidence: number;
  depth_m: number;
  track_id: number | null;
};
export function containRect(width: number, height: number, imageWidth: number, imageHeight: number) {
  if (![width, height, imageWidth, imageHeight].every((v) => Number.isFinite(v) && v > 0)) return null;
  const scale = Math.min(width / imageWidth, height / imageHeight);
  return {
    left: (width - imageWidth * scale) / 2,
    top: (height - imageHeight * scale) / 2,
    width: imageWidth * scale,
    height: imageHeight * scale,
    scale,
  };
}
function overlap(a: number[], b: number[]) {
  const area = (r: number[]) => Math.max(0, r[2] - r[0]) * Math.max(0, r[3] - r[1]);
  const intersection =
    Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0])) * Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
  return intersection / Math.max(1, area(a) + area(b) - intersection);
}
export function cameraBoxes(frame: DebugFrame | null): CameraBox[] {
  if (!frame) return [];
  const w = frame.image_width || 640,
    h = frame.image_height || 360;
  if (![w, h].every((v) => Number.isFinite(v) && v > 0)) return [];
  const tracks = frame.tracks.filter(
    (t) => t.observed && t.last_seen?.sec === frame.stamp.sec && t.last_seen.nanosec === frame.stamp.nanosec,
  );
  const source = frame.detections ?? tracks.map((t) => ({ ...t, has_depth: t.depth_m > 0 }));
  const used = new Set<number>();
  return source.flatMap((d) => {
    if (
      !Array.isArray(d.bbox) ||
      d.bbox.length !== 4 ||
      !d.bbox.every(Number.isFinite) ||
      !Number.isFinite(d.confidence) ||
      d.confidence < 0 ||
      d.confidence > 1
    )
      return [];
    const [a, b, c, e] = d.bbox;
    if (c <= a || e <= b) return [];
    const bbox: CameraBox['bbox'] = [
      Math.max(0, Math.min(w, a)),
      Math.max(0, Math.min(h, b)),
      Math.max(0, Math.min(w, c)),
      Math.max(0, Math.min(h, e)),
    ];
    if (bbox[2] <= bbox[0] || bbox[3] <= bbox[1]) return [];
    const matches = tracks.filter(
      (t) => !used.has(t.track_id) && t.class_id === d.class_id && overlap(t.bbox, bbox) >= 0.4,
    );
    const track = matches.length === 1 ? matches[0] : null;
    if (track) used.add(track.track_id);
    return [
      {
        bbox,
        class_name: d.class_name,
        confidence: d.confidence,
        depth_m: d.has_depth && Number.isFinite(d.depth_m) && d.depth_m > 0 ? d.depth_m : 0,
        track_id: track?.track_id ?? null,
      },
    ];
  });
}
