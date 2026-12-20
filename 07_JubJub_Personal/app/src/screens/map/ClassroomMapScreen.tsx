// A-02 시연 장소 지도 (실시간 · 지난 순찰). 서버 기준점으로 기존 순찰 지점을 자동 변환해요.
import { useMemo, useRef, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import type { ManagedPark } from '@/api/types';
import { Button, FilterBar, FilterChip, Header, Icon, Text } from '@/components';
import { classroomDemo } from '@/config/classroomDemo';
import { useClassroomRobots, useClassroomRoute } from '@/hooks/useClassroomDemo';
import { useDebugFrame } from '@/hooks/useDebugFrame';
import { livePathCoords, useLivePaths } from '@/hooks/useLivePaths';
import { usePatrolPath } from '@/hooks/usePatrols';
import { icons } from '@/icons';
import { colors, layout, softShadow, space } from '@/theme';
import { geoToCanvas, isRobotFresh, referenceTargets } from '@/utils/classroomCoordinates';
import { formatTime } from '@/utils/date';
import { loopPath } from '@/utils/route';

import { Classroom3dCanvas } from './Classroom3dCanvas';
import { ClassroomCanvas } from './ClassroomCanvas';
import { PastMapViewport } from './PastMapViewport';
import type { PastMapViewportHandle } from './PastMapViewport';
import { errorText, geoOf, pathCoords, patrolHeadline } from './pastPatrol';
import { PastPatrolPanel } from './PastPatrolPanel';
import { RobotCameraPanel } from './RobotCameraPanel';
import { usePastPatrol } from './usePastPatrol';

type Props = { park: ManagedPark; onBack: () => void; onEditRoute: () => void };
export function ClassroomMapScreen({ park, onBack, onEditRoute }: Props) {
  const { robots, error, now } = useClassroomRobots(park);
  const [selectedId, setSelectedId] = useState<string>();
  const robot = robots.find((item) => item.id === selectedId) ?? robots[0];
  const { route, error: routeError } = useClassroomRoute(park, robot?.id);
  const markers = route ? referenceTargets(route) : [];
  const [layer, setLayer] = useState<'live' | 'past' | 'camera'>('live');
  const [bodyHeight, setBodyHeight] = useState(600);
  const viewport = useRef<PastMapViewportHandle>(null);
  const pastOn = layer === 'past';
  const cameraOn = layer === 'camera';
  const { frame: debugFrame, connected: debugConnected } = useDebugFrame(robot?.id, cameraOn);
  const past = usePastPatrol(pastOn);
  const planned = useMemo(() => (route ? loopPath(route.points, route.station) : []), [route]);
  // 전체 순찰 경로와 현재 Nav2 예정 경로를 함께 보여줘요.
  const livePaths = useLivePaths(layer === 'live' && robot ? [robot.id] : []);
  const livePath = robot ? livePaths[robot.id] : undefined;
  const liveRoute = useMemo(() => livePathCoords(livePath?.plan), [livePath]);
  const fullRoute = useMemo(() => livePathCoords(livePath?.route), [livePath]);
  const { data: pastPath } = usePatrolPath(pastOn && past.selected?.hasPath ? past.selected.id : undefined, planned);
  const stops = [
    ...(pastPath?.errors ?? []).map((e, i) => ({
      id: `error-${i}`,
      position: geoOf(e),
      label: `${formatTime(new Date(e.time))} ${errorText(e.code)}`,
    })),
    ...(pastPath?.detections ?? [])
      .filter((d) => d.pickupResult === 'failed')
      .map((d) => ({
        id: `detection-${d.id}`,
        position: geoOf(d),
        label: `${formatTime(new Date(d.time))} 못 주움`,
      })),
  ].flatMap(({ position, ...stop }) => (position ? [{ ...stop, position }] : []));
  const outside = markers.some((marker) => !geoToCanvas(park.bounds, classroomDemo, marker.position).inside);
  const robotOutside =
    robot?.lat != null &&
    robot.lng != null &&
    !geoToCanvas(park.bounds, classroomDemo, { latitude: robot.lat, longitude: robot.lng }).inside;
  const MapCanvas = pastOn ? ClassroomCanvas : Classroom3dCanvas;

  return (
    <SafeAreaView style={s.screen} edges={['top']}>
      <Header title={park.name} onBack={onBack} />
      <FilterBar>
        <FilterChip label="실시간" selected={layer === 'live'} onPress={() => setLayer('live')} minWidth={92} />
        <FilterChip label="지난 순찰" selected={pastOn} onPress={() => setLayer('past')} minWidth={92} />
        <FilterChip label="모니터링" selected={cameraOn} onPress={() => setLayer('camera')} minWidth={92} />
      </FilterBar>
      <View style={s.body} onLayout={(event) => setBodyHeight(event.nativeEvent.layout.height)}>
        {cameraOn ? (
          <RobotCameraPanel
            robotName={robot?.name}
            robotStatus={robot?.status}
            batteryFallback={robot?.batteryVoltage}
            frame={debugFrame}
            connected={debugConnected}
            miniMap={
              <ClassroomCanvas
                key={`mini-${classroomDemo.mapId}`}
                bounds={park.bounds}
                robots={robots}
                selectedRobotId={robot?.id}
                markers={markers}
                detections={[]}
                now={now}
                patrolRoute={fullRoute}
                planned={liveRoute}
              />
            }
          />
        ) : (
          <View style={s.canvas}>
            <PastMapViewport key={layer} ref={viewport} enabled={pastOn}>
              <MapCanvas
                key={classroomDemo.mapId}
                bounds={park.bounds}
                robots={pastOn ? [] : robots}
                selectedRobotId={robot?.id}
                markers={markers}
                detections={[]}
                now={now}
                patrolRoute={pastOn ? undefined : fullRoute}
                planned={pastOn ? undefined : liveRoute}
                walked={pastOn ? pathCoords(pastPath) : undefined}
                stops={pastOn ? stops : undefined}
              />
            </PastMapViewport>
            <View style={s.liveBadge}>
              <Icon source={icons.radio} size={16} />
              <Text variant="12-semibold" color={robot?.status === 'error' && !pastOn ? 'error' : 'brandText'}>
                {pastOn
                  ? patrolHeadline(past.selected, pastPath, past.patrols)
                  : robot?.status === 'error'
                    ? '로봇 오류 · 멈춰 있어요'
                    : robot && !isRobotFresh(robot, now)
                      ? '연결 지연 · 마지막 위치'
                      : `실시간 · ${robot?.lastSeenAt ? formatTime(new Date(robot.lastSeenAt)) : '--:--'} 갱신`}
              </Text>
            </View>
            {pastOn ? (
              <View style={s.pastControls}>
                <Pressable
                  style={s.controlButton}
                  onPress={() => viewport.current?.reset()}
                  accessibilityRole="button"
                  accessibilityLabel="지도 가운데로"
                >
                  <Icon source={icons.locateFixed} size={20} />
                </Pressable>
                <Pressable
                  style={s.controlButton}
                  onPress={() => viewport.current?.zoomIn()}
                  accessibilityRole="button"
                  accessibilityLabel="확대"
                >
                  <Icon source={icons.plus} size={20} />
                </Pressable>
                <Pressable
                  style={s.controlButton}
                  onPress={() => viewport.current?.zoomOut()}
                  accessibilityRole="button"
                  accessibilityLabel="축소"
                >
                  <Icon source={icons.minus} size={20} />
                </Pressable>
              </View>
            ) : null}
            {!pastOn ? (
              <View style={s.bottomInfo}>
                {robots.length > 1 ? (
                  <ScrollView horizontal contentContainerStyle={s.row} showsHorizontalScrollIndicator={false}>
                    {robots.map((item) => (
                      <FilterChip
                        key={item.id}
                        label={item.name}
                        selected={robot?.id === item.id}
                        onPress={() => setSelectedId(item.id)}
                      />
                    ))}
                  </ScrollView>
                ) : null}
                {error || routeError || outside || robotOutside ? (
                  <Text variant="12-regular" color="error">
                    {routeError?.message || error?.message || '지도 밖 좌표가 있어요. 공원 기준점을 확인해 주세요.'}
                  </Text>
                ) : null}
                <Button label="경로 편집" onPress={onEditRoute} />
              </View>
            ) : null}
          </View>
        )}
        {pastOn ? (
          <PastPatrolPanel
            availableHeight={bodyHeight}
            date={past.date}
            today={past.today}
            onDateChange={past.changeDate}
            patrols={past.patrols}
            error={past.error}
            onRetry={past.reload}
            selectedId={past.selected?.id}
            onSelect={past.select}
          />
        ) : null}
      </View>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  body: { flex: 1 },
  canvas: { flex: 1 },
  row: { flexDirection: 'row', gap: space[8] },
  liveBadge: {
    position: 'absolute',
    top: 16,
    left: space[16],
    right: 76,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    backgroundColor: colors.card,
    borderRadius: 12,
    padding: space[8],
    ...softShadow,
  },
  controls: { position: 'absolute', right: space[16], top: 16, gap: space[8] },
  pastControls: { position: 'absolute', right: space[16], bottom: 12, flexDirection: 'row', gap: space[8] },
  controlButton: {
    width: layout.touchMin,
    height: layout.touchMin,
    borderRadius: 14,
    backgroundColor: colors.card,
    alignItems: 'center',
    justifyContent: 'center',
    ...softShadow,
  },
  bottomInfo: { position: 'absolute', bottom: 14, left: space[16], right: space[16], gap: space[12] },
});
