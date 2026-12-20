import { useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import { ParkMap } from '@/components';
import type { ParkMapProps } from '@/components/parkMapTypes';
import { classroomDemo } from '@/config/classroomDemo';
import { useClassroomDemoPark } from '@/hooks/useClassroomDemo';
import { ClassroomCanvas } from '@/screens/map/ClassroomCanvas';
import { canvasPointToGeo, geoToCanvas, mapPressPoint } from '@/utils/classroomCoordinates';
import { isInPark } from '@/utils/geo';

/** 시연 장소의 지도·초기 설정·분리수거장·경로 편집에 공통으로 사용해요. */
export function ClassroomParkMap(props: ParkMapProps & { catalogId?: string }) {
  const park = useClassroomDemoPark();
  const [viewport, setViewport] = useState({ width: 0, height: 0 });
  const { catalogId, ...mapProps } = props;
  const sameBounds =
    park &&
    ['southWest', 'northEast'].every((key) => {
      const side = key as 'southWest' | 'northEast';
      return (
        park.bounds[side].latitude === props.bounds[side].latitude &&
        park.bounds[side].longitude === props.bounds[side].longitude
      );
    });
  if (!park || (catalogId ? park.catalogId !== catalogId : !sameBounds)) return <ParkMap {...mapProps} />;
  const markers = (props.markers ?? [])
    .filter((m) => m.kind === 'station' || m.kind === 'point')
    .map((m) => ({ id: m.id, name: m.label ?? '', kind: m.kind as 'station' | 'point', position: m.position }));
  return (
    <View>
      <Pressable
        style={[props.style, { height: 480 }]}
        accessibilityLabel="Classroom route editor"
        onLayout={({ nativeEvent }) => setViewport(nativeEvent.layout)}
        onPress={(event) => {
          const point = mapPressPoint(event.nativeEvent, event.currentTarget, viewport);
          if (!point) return;
          const p = canvasPointToGeo(park.bounds, classroomDemo, viewport, point);
          if (!p) return;
          if (props.onMarkerPress) {
            const marker = (props.markers ?? []).find((item) => {
              const a = geoToCanvas(park.bounds, classroomDemo, item.position);
              const b = geoToCanvas(park.bounds, classroomDemo, p);
              const scale = Math.min(viewport.width / classroomDemo.width, viewport.height / classroomDemo.height);
              return Math.hypot(a.x - b.x, a.y - b.y) * scale <= 18;
            });
            if (marker) {
              props.onMarkerPress(marker.id);
              return;
            }
          }
          if (isInPark(park.bounds, park.area, p)) props.onLongPress?.(p);
          else props.onLongPressOutside?.(p);
        }}
      >
        <View pointerEvents="none" style={StyleSheet.absoluteFill}>
          <ClassroomCanvas bounds={park.bounds} robots={[]} markers={markers} now={0} />
        </View>
        {props.children}
      </Pressable>
    </View>
  );
}
