// A-02 지도 (실시간 · 지난 순찰). 웹에서는 OpenStreetMap, 개발용 빌드에서는 네이버 지도, Expo Go에서는 도식 지도를 보여 줘요.
import type { BottomTabScreenProps } from '@react-navigation/bottom-tabs';
import type { CompositeScreenProps } from '@react-navigation/native';
import { useFocusEffect } from '@react-navigation/native';
import type { NativeStackScreenProps } from '@react-navigation/native-stack';
import { useCallback, useMemo, useRef, useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import type { LatLng, MapDetection, PatrolPath, SavedRobotRoute, SavedRouteMap } from '@/api/types';
import { Button, FilterBar, FilterChip, Header, Icon, ParkMap, Text } from '@/components';
import type { ParkMapHandle, ParkMapMarker, ParkMapRoute } from '@/components';
import { useClassroomDemoPark } from '@/hooks/useClassroomDemo';
import { useDebugFrame } from '@/hooks/useDebugFrame';
import { livePathCoords, useLivePaths } from '@/hooks/useLivePaths';
import { useSavedRouteMap } from '@/hooks/useMap';
import { usePatrolPath } from '@/hooks/usePatrols';
import { selectRobot } from '@/hooks/useSelectedRobot';
import { icons } from '@/icons';
import type { RootParams, TabParams } from '@/navigation';
import { colors, layout, radius, softShadow, space } from '@/theme';
import { formatTime } from '@/utils/date';
import { distanceMeters } from '@/utils/geo';

import { ClassroomMapScreen } from './map/ClassroomMapScreen';
import { MapRefreshArea } from './map/MapRefreshArea';
import { MapSheet } from './map/MapSheet';
import type { MapSelection } from './map/MapSheet';
import { errorText, geoOf, pathCoords, patrolHeadline } from './map/pastPatrol';
import { PastPatrolPanel } from './map/PastPatrolPanel';
import { RobotCameraPanel } from './map/RobotCameraPanel';
import { usePastPatrol } from './map/usePastPatrol';

/** 탐지 위치와 가장 가까운 순찰 지점 이름 (상세 카드 제목) */
function nearestPlace(data: SavedRouteMap, position: LatLng) {
  let best: { name: string; d: number } | null = null;
  data.routes.forEach((r) =>
    r.points.forEach((p) => {
      const d = distanceMeters(p.position, position);
      if (!best || d < best.d) best = { name: p.name, d };
    }),
  );
  const found = best as { name: string; d: number } | null;
  return found && found.d < 150 ? `${found.name} 근처` : '집기 불가 쓰레기';
}

/** 로봇마다 경로 색을 달리해요 (시안: Jubi 1 파랑 · Jubi 2 주황) */

/** 분리수거장에서 출발해 순찰 지점을 순서대로 돌고 분리수거장으로 돌아오는 점선 */
function loopOf(route: SavedRobotRoute): LatLng[] {
  const points = route.points.map((p) => p.position);
  if (route.station) return [route.station, ...points, route.station];
  return points.length > 1 ? [...points, points[0]] : points;
}

function markersOf(data: SavedRouteMap): ParkMapMarker[] {
  const stations: ParkMapMarker[] = data.stations.map((st) => ({
    id: `station-${st.id}`,
    kind: 'station',
    position: st.position,
    label: st.name,
  }));
  // 로봇이 한 대면 지점에 순서 번호를 보여 줘요. 여러 대면 번호가 겹쳐 헷갈리니 이름만 보여요.
  const single = data.routes.length === 1;
  const points: ParkMapMarker[] = data.routes.flatMap((route, r) =>
    route.points.map((p, i) => ({
      id: `point-${r}-${p.id}`,
      kind: 'point' as const,
      position: p.position,
      label: single ? p.name : `${route.robotName} · ${p.name}`,
      order: single ? i + 1 : undefined,
    })),
  );
  const robots: ParkMapMarker[] = data.routes.flatMap((route, r) =>
    route.position
      ? [{ id: `robot-${route.robotId ?? r}`, kind: 'robot', position: route.position, showLabel: false }]
      : [],
  );
  // 집기 불가 쓰레기 (최근 7일, 줍지 못한 것)
  return [...stations, ...points, ...robots];
}

/** 지난 순찰 지도: 분리수거장 · 그 순찰에서 줍지 못한 쓰레기 · 멈춘 곳 */
function pastMarkersOf(data: SavedRouteMap, path: PatrolPath | null): ParkMapMarker[] {
  const stations: ParkMapMarker[] = data.stations.map((st) => ({
    id: `station-${st.id}`,
    kind: 'station',
    position: st.position,
    label: st.name,
  }));
  const failed: ParkMapMarker[] = (path?.detections ?? []).flatMap((d) => {
    const position = geoOf(d);
    return d.pickupResult === 'failed' && position
      ? [
          {
            id: `past-detection-${d.id}`,
            kind: 'unpickable' as const,
            position,
            label: `${MATERIAL_SHORT[d.material] ?? '쓰레기'} · ${formatTime(new Date(d.time))}`,
          },
        ]
      : [];
  });
  const stops: ParkMapMarker[] = (path?.errors ?? []).flatMap((e, i) => {
    const position = geoOf(e);
    return position
      ? [
          {
            id: `past-error-${i}`,
            kind: 'robot' as const,
            position,
            label: `${formatTime(new Date(e.time))} ${errorText(e.code)}`,
          },
        ]
      : [];
  });
  return [...stations, ...failed, ...stops];
}

const MATERIAL_SHORT: Record<MapDetection['material'], string> = {
  plastic: '페트',
  can: '캔',
  glass: '깨진 유리',
  general: '쓰레기',
};

type Props = CompositeScreenProps<BottomTabScreenProps<TabParams, 'Map'>, NativeStackScreenProps<RootParams>>;

export function MapScreen(props: Props) {
  const park = useClassroomDemoPark();
  return park ? (
    <ClassroomMapScreen
      key={`${park.id}:${park.catalogId}`}
      park={park}
      onBack={() => props.navigation.navigate('Home')}
      onEditRoute={() => props.navigation.navigate('RouteEdit')}
    />
  ) : (
    <OutdoorMapScreen {...props} />
  );
}

function OutdoorMapScreen({ navigation }: Props) {
  const [layer, setLayer] = useState<'live' | 'past' | 'camera'>('live');
  const { data, error, reload, refresh: refreshMapOverview } = useSavedRouteMap();
  const map = useRef<ParkMapHandle>(null);
  // 경로 설정 · 편집을 마치고 돌아오면 바로 새 경로가 보이게 다시 불러와요.
  useFocusEffect(useCallback(() => reload(), [reload]));

  // 로봇이 보낸 전체 경로는 초록, 현재 이동 경로는 진한 파란색 실선으로 표시해요.
  const robotIds = (data?.routes ?? []).flatMap((route) => (route.robotId ? [route.robotId] : []));
  const cameraOn = layer === 'camera';
  const primaryRoute = data?.routes.find((r) => r.robotId) ?? data?.routes[0];
  const { frame: debugFrame, connected: debugConnected } = useDebugFrame(primaryRoute?.robotId ?? undefined, cameraOn);
  const livePaths = useLivePaths(layer !== 'past' ? robotIds : []);
  const routes = useMemo<ParkMapRoute[]>(
    () =>
      data?.routes.flatMap((route, i) => {
        const id = route.robotId ?? `route-${i}`;
        const live = route.robotId ? livePaths[route.robotId] : undefined;
        const full = livePathCoords(live?.route);
        const ahead = livePathCoords(live?.plan);
        return [
          ...(full.length > 1 ? [{ id: `${id}-full`, coords: full, color: colors.patrolRoute, solid: true }] : []),
          ...(ahead.length > 1
            ? [{ id: `${id}-plan`, coords: ahead, color: colors.navPlan, width: 5, solid: true }]
            : []),
        ];
      }) ?? [],
    [data, livePaths],
  );
  // 지난 순찰에는 실제로 지나간 길만 그려요. planned는 목업 경로 생성에만 사용해요.
  const pastOn = layer === 'past';
  const [bodyHeight, setBodyHeight] = useState(600);
  const past = usePastPatrol(pastOn);
  const pastRobotRoute =
    data?.routes.find((r) => r.robotName === past.selected?.robotName && r.points.length) ??
    data?.routes.find((r) => r.points.length);
  const planned = useMemo(() => (pastRobotRoute ? loopOf(pastRobotRoute) : []), [pastRobotRoute]);
  const { data: pastPath, refresh: refreshPath } = usePatrolPath(
    pastOn && past.selected?.hasPath ? past.selected.id : undefined,
    planned,
  );
  const refreshMap = async () => {
    await Promise.all([refreshMapOverview(), ...(pastOn ? [past.refresh(), refreshPath()] : [])]);
  };
  const pastRoutes = useMemo<ParkMapRoute[]>(() => {
    const walked = pathCoords(pastPath);
    return [
      ...(walked.length > 1 ? [{ id: 'past-walked', coords: walked, color: colors.brandText, solid: true }] : []),
    ];
  }, [pastPath]);

  // 실제로 기록된 경로가 있을 때만 그 경로에 지도를 맞춰요.
  const pastFocus = useMemo(() => {
    const walked = pathCoords(pastPath);
    return walked.length > 1 ? walked : [];
  }, [pastPath]);

  const markers = useMemo(
    () => (data ? (layer === 'past' ? pastMarkersOf(data, pastPath) : markersOf(data)) : []),
    [data, layer, pastPath],
  );
  const hasRoute = !!data?.routes.some((route) => route.points.length > 0);
  const [selection, setSelection] = useState<MapSelection | null>(null);
  // 오류로 멈춘 로봇이 있으면 위 안내를 바꿔요 (A-02 지도 - 로봇 오류)
  const stopped = data?.routes.find((r) => r.status === 'error');

  /** 마커 id → 상세 카드 (A-03) */
  const openMarker = (id: string) => {
    if (!data || layer === 'past') return;
    if (id.startsWith('detection-')) {
      const detection = data.detections.find((d) => `detection-${d.id}` === id);
      if (detection) setSelection({ kind: 'detection', detection, place: nearestPlace(data, detection.position) });
    } else if (id.startsWith('robot-')) {
      const route = data.routes.find((r, i) => `robot-${r.robotId ?? i}` === id);
      if (route) setSelection({ kind: 'robot', route });
    } else if (id.startsWith('point-')) {
      data.routes.forEach((r, ri) =>
        r.points.forEach((p, i) => {
          if (`point-${ri}-${p.id}` === id)
            setSelection({ kind: 'point', point: p, order: i + 1, robotName: r.robotName });
        }),
      );
    } else if (id.startsWith('station-')) {
      const st = data.stations.find((x) => `station-${x.id}` === id);
      if (st) setSelection({ kind: 'station', name: st.name });
    }
  };

  return (
    <SafeAreaView style={s.screen} edges={['top']}>
      <Header title={data?.parkName ?? '실시간'} onBack={() => navigation.navigate('Home')} />
      <FilterBar>
        <FilterChip label="실시간" selected={layer === 'live'} onPress={() => setLayer('live')} minWidth={92} />
        <FilterChip
          label="지난 순찰"
          selected={layer === 'past'}
          onPress={() => {
            setLayer('past');
            setSelection(null);
          }}
          minWidth={92}
        />
        <FilterChip
          label="모니터링"
          selected={cameraOn}
          onPress={() => {
            setLayer('camera');
            setSelection(null);
          }}
          minWidth={92}
        />
      </FilterBar>

      <View style={s.body} onLayout={(event) => setBodyHeight(event.nativeEvent.layout.height)}>
        {cameraOn ? (
          <RobotCameraPanel
            robotName={primaryRoute?.robotName}
            robotStatus={primaryRoute?.status}
            batteryFallback={primaryRoute?.batteryVoltage}
            frame={debugFrame}
            connected={debugConnected}
            miniMap={
              data ? (
                <ParkMap style={s.map} bounds={data.bounds} area={data.area} routes={routes} markers={markers} />
              ) : (
                <View style={s.map} />
              )
            }
          />
        ) : (
          <MapRefreshArea onRefresh={refreshMap} enabled={!pastOn}>
            {data ? (
              <ParkMap
                ref={map}
                style={s.map}
                bounds={data.bounds}
                area={data.area}
                routes={layer === 'past' ? pastRoutes : routes}
                focus={layer === 'past' ? pastFocus : undefined}
                markers={markers}
                onMarkerPress={openMarker}
              />
            ) : (
              <View style={s.map} />
            )}

            {/* 실시간 상태 */}
            <View style={[s.liveBadge, pastOn ? s.pastBadge : null]}>
              <Icon source={icons.radio} size={16} />
              <Text variant="12-semibold" color={stopped && layer === 'live' ? 'error' : 'brandText'}>
                {layer === 'past'
                  ? patrolHeadline(past.selected, pastPath, past.patrols)
                  : stopped
                    ? `로봇 오류 · ${stopped.errorSince ? `${formatTime(new Date(stopped.errorSince))}부터 ` : ''}멈춰 있어요`
                    : `실시간 · ${data ? formatTime(new Date(data.updatedAt)) : '--:--'} 갱신`}
              </Text>
            </View>

            {/* 불러오기 실패 · 아직 경로 없음 */}
            {error && !data ? (
              <View style={s.notice}>
                <Text variant="13-regular" color="error">
                  {error.message}
                </Text>
                <Button label="다시 불러오기" variant="soft" onPress={reload} />
              </View>
            ) : data && !hasRoute && layer === 'live' ? (
              <View style={s.notice}>
                <Text variant="15-bold">아직 저장된 순찰 경로가 없어요</Text>
                <Text variant="13-regular" color="textSub">
                  경로를 정하면 분리수거장과 순찰 지점을 잇는 경로가 지도에 보여요.
                </Text>
                <Button label="경로 정하기" onPress={() => navigation.navigate('RouteSetup')} />
              </View>
            ) : null}

            {/* 지도 조작 */}
            <View style={pastOn ? s.pastControls : s.controls}>
              <Pressable
                style={s.controlButton}
                onPress={() => map.current?.recenter()}
                accessibilityRole="button"
                accessibilityLabel="공원 가운데로"
              >
                <Icon source={icons.locateFixed} size={20} />
              </Pressable>
              <Pressable
                style={s.controlButton}
                onPress={() => map.current?.zoomIn()}
                accessibilityRole="button"
                accessibilityLabel="확대"
              >
                <Icon source={icons.plus} size={20} />
              </Pressable>
              <Pressable
                style={s.controlButton}
                onPress={() => map.current?.zoomOut()}
                accessibilityRole="button"
                accessibilityLabel="축소"
              >
                <Icon source={icons.minus} size={20} />
              </Pressable>
            </View>

            {/* 지도 하단 정보 */}
            {selection ? (
              <MapSheet
                selection={selection}
                onClose={() => setSelection(null)}
                onAlerts={() => navigation.navigate('Alerts')}
                onRobotHome={(robotId) => {
                  selectRobot(robotId);
                  navigation.navigate('Home');
                }}
                onEditRoute={() => navigation.navigate('RouteEdit')}
                onStations={() => navigation.navigate('Stations')}
              />
            ) : layer === 'past' ? null : (
              <View style={s.bottomInfo}>
                {hasRoute ? <Button label="경로 편집" onPress={() => navigation.navigate('RouteEdit')} /> : null}
              </View>
            )}
          </MapRefreshArea>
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
  map: { flex: 1, backgroundColor: colors.map },
  liveBadge: {
    position: 'absolute',
    left: space[16],
    top: 68,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: space[12],
    paddingVertical: 9,
    borderRadius: 12,
    backgroundColor: colors.card,
    ...softShadow,
  },
  controls: { position: 'absolute', right: space[16], top: 68, gap: space[8] },
  pastControls: { position: 'absolute', right: space[16], bottom: 12, flexDirection: 'row', gap: space[8] },
  pastBadge: { top: 12, right: space[16] },
  controlButton: {
    width: layout.touchMin,
    height: layout.touchMin,
    borderRadius: 14,
    backgroundColor: colors.card,
    alignItems: 'center',
    justifyContent: 'center',
    ...softShadow,
  },
  bottomInfo: { position: 'absolute', left: space[16], right: space[16], bottom: 14, gap: space[12] },
  notice: {
    position: 'absolute',
    left: space[16],
    right: space[16],
    top: 124,
    gap: space[8],
    padding: space[16],
    borderRadius: radius[16],
    backgroundColor: colors.card,
    ...softShadow,
  },
});
