import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { ComponentProps } from 'react';
import { Animated, StyleSheet, View } from 'react-native';
import Svg, {
  Circle,
  ClipPath,
  Defs,
  G,
  Image as SvgImage,
  Line,
  Polyline,
  Rect,
  Text as SvgText,
} from 'react-native-svg';

import type { AssignedRobot, LatLng, ParkBounds } from '@/api/types';
import { classroomDemo as map } from '@/config/classroomDemo';
import { colors } from '@/theme';
import { geoToCanvas, isRobotFresh } from '@/utils/classroomCoordinates';
import type { ReferenceTarget } from '@/utils/classroomCoordinates';
import { registeredImageTiles } from '@/utils/classroomImageRegistration';
import { distanceMeters } from '@/utils/geo';
type Props = {
  bounds: ParkBounds;
  robots: AssignedRobot[];
  selectedRobotId?: string;
  markers: ReferenceTarget[];
  detections?: { id: string; position: LatLng }[];
  now: number;
  /**
   * 현재 이동 경로(진한 파란색 실선)와 로봇이 실제로 지나간 길(실선).
   * 실시간에는 순찰 중 로봇이 보낸 지나갈 경로 · 지나간 경로, 지난 순찰에는 저장된 경로예요.
   */
  planned?: LatLng[];
  /** 로봇이 보낸 전체 경로: 현재 이동 경로 아래 초록색 실선으로 표시해요. */
  patrolRoute?: LatLng[];
  walked?: LatLng[];
  /** 지난 순찰: 멈춘 곳 · 줍지 못한 쓰레기 표시 */
  stops?: { id: string; position: LatLng; label: string }[];
};
const AnimatedCircle = Animated.createAnimatedComponent(Circle);
const AnimatedLine = Animated.createAnimatedComponent(Line);
const unit = map.width / 234;
// 지도는 화면 너비(약 393pt)에 맞춰 늘어나서, 화면 1pt ≈ 234 / 393 unit 이에요.
const pt = (234 / 393) * unit;
const MARKER_GROW = pt; // 마커 지름을 2pt 키워요 (반지름 +1pt)
const TEXT_GROW = 2 * pt; // 글씨를 2pt 키워요
const LABEL_GAP = 1.5 * unit; // 마커 테두리와 글씨 사이
/** 글씨 크기 → 세로 가운데에 오도록 기준선을 내리는 값 */
const middle = (fontSize: number) => fontSize * 0.35;
const HALO = { stroke: colors.card, strokeWidth: 1.2 * unit, strokeLinejoin: 'round' as const };

const MARKER_R = 3.8 * unit + MARKER_GROW;
const ROBOT_R = 4 * unit + MARKER_GROW;
/** 마커 중심 → 이름 시작 x (반지름 + 테두리 절반 + 간격) */
const LABEL_X = MARKER_R + unit / 2 + LABEL_GAP;
const labelSize = (kind: ReferenceTarget['kind']) => (kind === 'station' ? 5.1 * unit : 4.5 * unit) + TEXT_GROW;

/** 흰 테두리 글씨: 흰 테두리를 먼저 그리고 그 위에 글자를 그려 배경 위에서도 잘 보여요 */
function HaloText(props: ComponentProps<typeof SvgText>) {
  return (
    <>
      <SvgText {...props} fill={colors.card} {...HALO} />
      <SvgText {...props} />
    </>
  );
}
const imageTiles = registeredImageTiles(map.imageRegistration);
function RobotMarker({ robot, bounds, now }: { robot: AssignedRobot; bounds: ParkBounds; now: number }) {
  const position = useMemo(() => ({ latitude: robot.lat!, longitude: robot.lng! }), [robot.lat, robot.lng]);
  const point = geoToCanvas(bounds, map, position);
  const [x] = useState(() => new Animated.Value(point.x));
  const [y] = useState(() => new Animated.Value(point.y));
  const previous = useRef(position);
  const fresh = isRobotFresh(robot, now);
  useEffect(() => {
    const animate = fresh && distanceMeters(previous.current, position) <= 2;
    previous.current = position;
    if (!animate) {
      x.setValue(point.x);
      y.setValue(point.y);
      return;
    }
    const animation = Animated.parallel([
      Animated.timing(x, { toValue: point.x, duration: map.animationMs, useNativeDriver: false }),
      Animated.timing(y, { toValue: point.y, duration: map.animationMs, useNativeDriver: false }),
    ]);
    animation.start();
    return () => animation.stop();
  }, [point.x, point.y, position, fresh, x, y]);
  const color = fresh ? colors.brandText : colors.textDisabled;
  return (
    <G id={`robot-position-${robot.id}`}>
      <AnimatedCircle cx={x} cy={y} r={ROBOT_R} fill={color} stroke={colors.card} strokeWidth={unit} />
      {robot.slamYaw != null && (
        <AnimatedLine
          x1={x}
          y1={y}
          x2={Animated.add(x, Math.cos(robot.slamYaw) * 8 * unit)}
          y2={Animated.add(y, -Math.sin(robot.slamYaw) * 8 * unit)}
          stroke={color}
          strokeWidth={1.5 * unit}
        />
      )}
    </G>
  );
}
export function ClassroomCanvas({
  bounds,
  robots,
  selectedRobotId,
  markers,
  detections = [],
  now,
  planned = [],
  patrolRoute = [],
  walked = [],
  stops = [],
}: Props) {
  const clipPrefix = `classroom-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const start = { x: map.width * map.startRatio.fx, y: map.height * map.startRatio.fy };
  const pixels = markers.map((marker) => ({ ...marker, pixel: geoToCanvas(bounds, map, marker.position) }));
  const line = (coords: LatLng[]) =>
    coords
      .map((p) => geoToCanvas(bounds, map, p))
      .map((p) => `${p.x},${p.y}`)
      .join(' ');
  return (
    <View style={s.root}>
      <Svg
        style={s.overlay}
        width="100%"
        height="100%"
        preserveAspectRatio="xMidYMid meet"
        viewBox={`0 0 ${map.width} ${map.height}`}
        accessibilityLabel="Classroom map"
      >
        <Defs>
          {imageTiles.map((tile, index) => (
            <ClipPath key={tile.id} id={`${clipPrefix}-${index}`}>
              <Rect x={tile.x} y={tile.y} width={tile.width + 2} height={tile.height + 2} />
            </ClipPath>
          ))}
        </Defs>
        {imageTiles.map((tile, index) => (
          <G key={tile.id} clipPath={`url(#${clipPrefix}-${index})`}>
            <SvgImage
              href={map.floorplanImage}
              x={tile.x - (tile.sx * tile.width) / tile.sw}
              y={tile.y - (tile.sy * tile.height) / tile.sh}
              width={(map.imageRegistration.width * tile.width) / tile.sw}
              height={(map.imageRegistration.height * tile.height) / tile.sh}
              preserveAspectRatio="none"
            />
          </G>
        ))}
        {patrolRoute.length > 1 ? (
          <Polyline
            points={line(patrolRoute)}
            fill="none"
            stroke={colors.patrolRoute}
            strokeWidth={unit}
            strokeLinecap="round"
          />
        ) : null}
        {planned.length > 1 ? (
          <Polyline
            points={line(planned)}
            fill="none"
            stroke={colors.navPlan}
            strokeWidth={2.8 * unit}
            strokeLinecap="round"
          />
        ) : null}
        {walked.length > 1 ? (
          <Polyline
            points={line(walked)}
            fill="none"
            stroke={colors.brandText}
            strokeWidth={2 * unit}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        ) : null}
        {pixels
          .filter((marker) => marker.pixel.inside)
          .map((marker, index) => (
            <G key={marker.id}>
              <Circle
                cx={marker.pixel.x}
                cy={marker.pixel.y}
                r={MARKER_R}
                fill={marker.kind === 'station' ? colors.done : colors.card}
                stroke={marker.kind === 'station' ? colors.card : colors.brandText}
                strokeWidth={unit}
              />
              {marker.kind === 'station' ? (
                // 초록 동그라미 안의 흰 S는 흰 테두리를 두르면 뭉개져서 테두리 없이 그려요
                <SvgText
                  x={marker.pixel.x}
                  y={marker.pixel.y + 2 * unit}
                  textAnchor="middle"
                  fontSize={4.5 * unit + TEXT_GROW}
                  fill={colors.card}
                >
                  S
                </SvgText>
              ) : (
                <HaloText
                  x={marker.pixel.x}
                  y={marker.pixel.y + 2 * unit}
                  textAnchor="middle"
                  fontSize={4.5 * unit + TEXT_GROW}
                  fill={colors.brandText}
                >
                  {index}
                </HaloText>
              )}
              {/* 이름은 마커 바로 오른쪽, 세로 가운데에 붙여요 */}
              <HaloText
                x={marker.pixel.x + LABEL_X}
                y={marker.pixel.y + middle(labelSize(marker.kind))}
                fontSize={labelSize(marker.kind)}
                fill={colors.text}
              >
                {marker.name}
              </HaloText>
            </G>
          ))}
        {detections.map((item) => {
          const p = geoToCanvas(bounds, map, item.position);
          return p.inside ? (
            <Circle
              key={item.id}
              cx={p.x}
              cy={p.y}
              r={2.5 * unit + MARKER_GROW}
              fill={colors.error}
              stroke={colors.card}
              strokeWidth={unit}
            />
          ) : null;
        })}
        {stops.map((stop) => {
          const p = geoToCanvas(bounds, map, stop.position);
          return p.inside ? (
            <G key={stop.id}>
              <Circle cx={p.x} cy={p.y} r={MARKER_R} fill={colors.error} stroke={colors.card} strokeWidth={unit} />
              <HaloText
                x={p.x + LABEL_X}
                y={p.y + middle(4.5 * unit + TEXT_GROW)}
                fontSize={4.5 * unit + TEXT_GROW}
                fill={colors.error}
              >
                {stop.label}
              </HaloText>
            </G>
          ) : null;
        })}
        <G id="slam-start-point">
          <Circle
            cx={start.x}
            cy={start.y}
            r={2.4 * unit + MARKER_GROW}
            fill={colors.card}
            stroke={colors.done}
            strokeWidth={1.5 * unit}
          />
          <Circle cx={start.x} cy={start.y} r={1.5 * unit + MARKER_GROW} fill={colors.done} />
        </G>
        {robots
          .filter(
            (robot) =>
              robot.id === selectedRobotId &&
              robot.lat != null &&
              robot.lng != null &&
              geoToCanvas(bounds, map, { latitude: robot.lat, longitude: robot.lng }).inside,
          )
          .map((robot) => (
            <RobotMarker key={robot.id} robot={robot} bounds={bounds} now={now} />
          ))}
      </Svg>
    </View>
  );
}
const s = StyleSheet.create({
  root: { flex: 1, minHeight: 0, minWidth: 0, backgroundColor: colors.bgPhoto, overflow: 'hidden' },
  // 절대 배치된 배경 이미지보다 앞에서 모든 마커를 그려요.
  overlay: { ...StyleSheet.absoluteFill, position: 'absolute', zIndex: 1 },
});
