import { useState } from 'react';
import { Linking, Pressable, ScrollView, StyleSheet, TextInput, View } from 'react-native';

import { ApiError } from '@/api/client';
import type { LatLng, Park, ParkArea, ParkBounds, PatrolPoint, PatrolSlot } from '@/api/types';
import { Icon, MapHint, PointList, PointNameSheet, ScheduleList, Text } from '@/components';
import type { ParkMapMarker } from '@/components';
import { ClassroomParkMap as ParkMap } from '@/components/ClassroomParkMap';
import { useParkSearch } from '@/hooks/useParks';
import { icons } from '@/icons';
import { colors, layout, radius, softShadow, space, typography } from '@/theme';
import { isTooFar, lapMinutes, loopPath, nextPatrolTime } from '@/utils/route';

const MAP_HEIGHT = 290;
const InfoBar = MapHint;

/** 분리수거장 + 순찰 지점 마커 */
function routeMarkers(points: PatrolPoint[], recycle: LatLng | null, recycleLabel = false): ParkMapMarker[] {
  return [
    ...(recycle
      ? [{ id: 'station', kind: 'station' as const, position: recycle, label: '분리수거장', showLabel: recycleLabel }]
      : []),
    ...points.map((p, i) => ({
      id: p.id,
      kind: 'point' as const,
      position: p.position,
      label: p.name,
      order: i + 1,
    })),
  ];
}

/** 공원 범위 밖 · 기존 지점에서 너무 먼 곳을 꾹 눌렀을 때 보여 줄 안내 */
function useOutsideNotice() {
  const [outside, setOutside] = useState(false);
  const [tooFar, setTooFar] = useState(false);
  return {
    outside,
    tooFar,
    onInside: () => {
      setOutside(false);
      setTooFar(false);
    },
    onOutside: () => {
      setOutside(true);
      setTooFar(false);
    },
    onTooFar: () => {
      setOutside(false);
      setTooFar(true);
    },
  };
}

/** 1km 제한 안내 문구 */
const TOO_FAR_TEXT = '기존 지점에서 1km 넘게 떨어져 있어요. 더 가까운 곳을 꾹 눌러 주세요';

/* ---------- 1. 안내 ---------- */
const GUIDE = [
  ['공원 찾기', '검색해서 Jubi가 일할 공원으로 이동해요'],
  ['분리수거장 위치', 'Jubi가 칸을 비우러 갈 곳을 1곳 정해요'],
  ['순찰 지점 찍기', '지도를 꾹 눌러 지점을 추가하고 이름을 붙여요'],
  ['순서', '지점을 돌 순서를 정해요'],
  ['순찰 시간표', '하루 중 언제 순찰할지 정해요'],
];

export function StepIntro() {
  return (
    <ScrollView contentContainerStyle={s.pad}>
      <Text variant="18-bold">{'Jubi가 돌 순찰 경로를\n처음 한 번 정해 주세요'}</Text>
      <Text variant="13-regular" color="textSub" lineHeight="relaxed">
        Jubi는 정해 준 지점을 순서대로 돌며 쓰레기를 주워요. 지점마다 붙인 이름은 알림과 기록에서 장소 이름으로 쓰여요.
      </Text>
      <View style={s.guideCard}>
        {GUIDE.map(([title, desc], i) => (
          <View key={title} style={s.guideRow}>
            <View style={s.guideNum}>
              <Text variant="13-regular-digits" color="brandText">
                {i + 1}
              </Text>
            </View>
            <View style={s.textCol}>
              <Text variant="15-bold">{title}</Text>
              <Text variant="13-regular" color="textSub" lineHeight="relaxed">
                {desc}
              </Text>
            </View>
          </View>
        ))}
      </View>
      <Text variant="13-regular" color="textSub" lineHeight="relaxed">
        {'나중에 지도 > 경로 편집에서 언제든 바꿀 수 있어요'}
      </Text>
    </ScrollView>
  );
}

/* ---------- 2. 공원 찾기 ---------- */
export function StepPark({ park, onPick }: { park: Park | null; onPick: (p: Park | null) => void }) {
  const [query, setQuery] = useState(park?.name ?? '');
  const q = query.trim();
  const search = useParkSearch(q);
  const results = search.items;

  const clearSearch = () => {
    setQuery('');
    onPick(null);
  };

  const listTitle = search.loading ? '찾는 중이에요…' : `검색 결과 ${results.length}곳${search.hasMore ? ' 이상' : ''}`;
  const errorText = !search.error
    ? undefined
    : search.error instanceof ApiError && search.error.status === 401
      ? '로그인이 만료됐어요. 다시 로그인해 주세요'
      : search.error.message;

  return (
    <View style={s.flex}>
      <View style={[s.padTight, { gap: space[8] }]}>
        <Text variant="18-bold">Jubi가 일할 공원을 찾아 주세요</Text>
        {!search.active ? (
          <Text variant="13-regular" color="textSub" lineHeight="relaxed">
            공원 이름이나 주소로 찾으면 지도가 그곳으로 이동해요
          </Text>
        ) : null}
        <View style={s.search}>
          <Icon source={icons.search} size={20} />
          <TextInput
            value={query}
            onChangeText={(t) => {
              setQuery(t);
              if (park && !t.includes(park.name)) onPick(null);
            }}
            placeholder="공원 이름이나 주소를 입력해요"
            placeholderTextColor={colors.textSub}
            style={[s.searchInput, q ? s.searchInputFilled : null]}
            accessibilityLabel="공원 검색"
            returnKeyType="search"
          />
          {search.active ? (
            <Pressable onPress={clearSearch} hitSlop={8} accessibilityLabel="검색어 지우기">
              <Icon source={icons.xCircle} size={18} />
            </Pressable>
          ) : null}
        </View>

        {search.active ? (
          <>
            <Text variant="12-semibold" color={errorText ? 'error' : 'textSub'} style={s.mt4}>
              {errorText ?? listTitle}
            </Text>
            <ScrollView style={s.results} contentContainerStyle={s.resultsContent} nestedScrollEnabled>
              {search.loading || errorText ? null : results.length === 0 ? (
                <Text variant="13-regular" color="textSub" style={s.p12}>
                  찾는 공원이 없어요. 다른 이름으로 찾아 보세요
                </Text>
              ) : (
                results.map((p) => {
                  const on = park?.id === p.id;
                  return (
                    <Pressable
                      key={p.id}
                      onPress={() => onPick(p)}
                      style={[s.result, on ? { backgroundColor: colors.bgSelected } : null]}
                    >
                      <View style={s.pinCircle}>
                        <Icon source={icons.mapPin} size={20} />
                      </View>
                      <View style={s.textColLoose}>
                        <Text variant="14-bold" color={on ? 'brandText' : 'text'}>
                          {p.name}
                        </Text>
                        <Text variant="12-regular" color="textSub">
                          {p.address}
                        </Text>
                      </View>
                      {on ? <Icon source={icons.checkBrand} size={20} /> : null}
                    </Pressable>
                  );
                })
              )}
              {search.hasMore && !search.loading ? (
                <Pressable style={s.more} onPress={search.loadMore} accessibilityRole="button">
                  <Text variant="13-semibold" color="brandText">
                    {search.loadingMore ? '불러오는 중…' : '더 보기'}
                  </Text>
                </Pressable>
              ) : null}
            </ScrollView>
          </>
        ) : null}
      </View>

      <View style={s.flexMt8}>
        {park ? (
          // 고른 공원 범위로 지도가 옮겨가요. 공원 밖으로는 움직이지 않아요.
          <ParkMap key={park.id} style={s.fill} bounds={park.bounds} area={park.area}>
            <View style={[s.parkPinWrap, { top: 60 }]} pointerEvents="none">
              <View style={s.parkPin}>
                <Icon source={icons.mapPinWhite} size={22} />
              </View>
              <View style={s.parkLabel}>
                <Text variant="12-bold" color="brandText">
                  {park.name}
                </Text>
              </View>
            </View>
            {/* 공원 경계 출처 (ODbL) */}
            <Pressable
              style={s.attribution}
              onPress={() => Linking.openURL('https://www.openstreetmap.org/copyright')}
              accessibilityRole="link"
            >
              <Text variant="10-regular" color="textSub">
                공원 경계 © OpenStreetMap contributors
              </Text>
            </Pressable>
          </ParkMap>
        ) : (
          // 아직 공원을 고르지 않았을 때: 흐린 도식 지도 + 안내
          <View style={[s.fill, s.mapPlaceholder]}>
            <View style={s.placeholderImage} pointerEvents="none">
              <Icon source={icons.parkMapBase} width={390} height={500} />
            </View>
            <View style={s.mapChip} pointerEvents="none">
              <Icon source={icons.searchSmall} size={14} />
              <Text variant="12-semibold" color="brandText">
                공원을 찾으면 지도가 그곳으로 이동해요
              </Text>
            </View>
          </View>
        )}
      </View>
    </View>
  );
}

/* ---------- 3. 분리수거장 위치 (지도를 꾹 눌러 정해요) ---------- */
export function StepRecycle({
  bounds,
  area,
  recycle,
  points = [],
  onSet,
}: {
  bounds: ParkBounds;
  area: ParkArea;
  recycle: LatLng | null;
  /** 이미 찍은 순찰 지점 (뒤로 와서 분리수거장을 옮길 때 1km 제한에 써요) */
  points?: PatrolPoint[];
  onSet: (p: LatLng) => void;
}) {
  const notice = useOutsideNotice();
  return (
    <ScrollView contentContainerStyle={{ paddingBottom: space[16] }}>
      <View style={[s.padTight, { gap: space[8], paddingBottom: space[12] }]}>
        <Text variant="18-bold">분리수거장 위치를 정해 주세요</Text>
        <Text variant="13-regular" color="textSub" lineHeight="relaxed">
          Jubi가 칸을 비우러 가는 곳이에요. 1곳만 정할 수 있어요
        </Text>
        {/* 분리수거장은 순찰의 출발 · 종료 지점이에요 */}
        <View style={s.startEndNote}>
          <Icon source={icons.legendRecycle} size={18} />
          <Text variant="13-semibold" color="textDone" style={s.flex1}>
            로봇이 여기서 출발해 여기로 돌아와요
          </Text>
        </View>
      </View>
      <ParkMap
        style={s.mapBox}
        bounds={bounds}
        area={area}
        markers={routeMarkers(points, recycle, true)}
        onLongPress={(p) => {
          // 이미 찍은 순찰 지점이 있으면(뒤로 와서 옮길 때) 그 지점들에서 1km 안에만 둘 수 있어요
          if (
            isTooFar(
              p,
              points.map((pt) => pt.position),
            )
          ) {
            notice.onTooFar();
            return;
          }
          notice.onInside();
          onSet(p);
        }}
        onLongPressOutside={notice.onOutside}
      />
      <InfoBar
        tone={notice.outside || notice.tooFar ? 'error' : 'brand'}
        text={
          notice.outside
            ? '공원 밖이에요. 공원 안을 꾹 눌러 주세요'
            : notice.tooFar
              ? TOO_FAR_TEXT
              : recycle
                ? '다른 곳을 꾹 누르면 위치를 옮길 수 있어요'
                : '지도를 꾹 눌러 분리수거장 위치를 찍어요'
        }
      />
      <View style={s.padTop}>
        <View style={s.legendCard}>
          <View style={s.legendRow}>
            <View style={s.legendRecycle}>
              <Icon source={icons.markerRecycle} size={22} />
            </View>
            <View style={s.textCol}>
              <Text variant="13-semibold">분리수거장</Text>
              <Text variant="12-regular" color="textSub">
                Jubi가 칸을 비우는 곳 · 1곳
              </Text>
              <Text variant="12-regular" color="textSub">
                순찰을 여기서 출발해 여기로 돌아와요
              </Text>
            </View>
            <Text variant="12-semibold" color={recycle ? 'textDone' : 'textSub'}>
              {recycle ? '정했어요' : '아직 안 정했어요'}
            </Text>
          </View>
          <View style={s.divider} />
          <View style={s.legendRow}>
            <View style={s.iconCol}>
              <View style={s.legendPoint}>
                <Text variant="14-bold-digits" color="card">
                  1
                </Text>
              </View>
            </View>
            <View style={s.textCol}>
              <Text variant="13-semibold">순찰 지점</Text>
              <Text variant="12-regular" color="textSub">
                쓰레기를 줍는 곳 · 다음 단계에서 찍어요
              </Text>
            </View>
          </View>
        </View>
      </View>
    </ScrollView>
  );
}

/* ---------- 4. 순찰 지점 찍기 ---------- */
export function StepPoints({
  bounds,
  area,
  points,
  recycle,
  references = [],
  onAdd,
  onRemove,
}: {
  bounds: ParkBounds;
  area: ParkArea;
  points: PatrolPoint[];
  recycle: LatLng | null;
  /** 다른 로봇의 저장된 경로 (C-03 Jubi 2 - 다른 로봇 경로 참고). 회색 점선으로 겹쳐 보여요. */
  references?: ReferenceRoute[];
  onAdd: (p: PatrolPoint) => void;
  onRemove: (i: number) => void;
}) {
  const [pending, setPending] = useState<LatLng | null>(null);
  const notice = useOutsideNotice();
  // 처음에는 경로가 있는 첫 로봇을 참고해요
  const [refId, setRefId] = useState<string | null>(references.find((r) => r.points.length > 0)?.id ?? null);
  const [menuOpen, setMenuOpen] = useState(false);
  const ref = references.find((r) => r.id === refId && r.points.length > 0);

  return (
    <>
      <ScrollView contentContainerStyle={{ paddingBottom: space[16] }}>
        <ParkMap
          style={s.mapBox}
          bounds={bounds}
          area={area}
          markers={routeMarkers(points, recycle)}
          route={recycle ? [recycle, ...points.map((p) => p.position)] : points.map((p) => p.position)}
          routes={
            ref
              ? [{ id: `ref-${ref.id}`, coords: loopPath(ref.points, ref.station), color: colors.textDisabled }]
              : undefined
          }
          onLongPress={(p) => {
            setMenuOpen(false);
            // 이미 찍은 지점(분리수거장 포함)에서 1km 넘게 떨어진 곳에는 핀을 꽂지 않아요
            const existing = [...(recycle ? [recycle] : []), ...points.map((pt) => pt.position)];
            if (isTooFar(p, existing)) {
              notice.onTooFar();
              return;
            }
            notice.onInside();
            setPending(p);
          }}
          onLongPressOutside={notice.onOutside}
        >
          {references.length ? (
            <ReferencePicker
              references={references}
              current={ref}
              open={menuOpen}
              onToggle={() => setMenuOpen((o) => !o)}
              onPick={(id) => {
                setRefId(id);
                setMenuOpen(false);
              }}
            />
          ) : null}
        </ParkMap>
        <InfoBar
          tone={notice.outside || notice.tooFar ? 'error' : 'brand'}
          text={
            notice.outside
              ? '공원 밖이에요. 공원 안을 꾹 눌러 주세요'
              : notice.tooFar
                ? TOO_FAR_TEXT
                : ref
                  ? '회색은 다른 로봇 경로예요 · 꾹 눌러 지점 추가'
                  : '지도를 꾹 눌러 순찰 지점을 추가해요'
          }
        />
        <View style={s.listHead}>
          <Text variant="17-bold">순찰 지점</Text>
          <Text variant="12-regular" color="textSub">
            {points.length}개 지점 · 약 {lapMinutes(points, recycle)}분
          </Text>
        </View>
        <View style={s.padX}>
          <PointList points={points} onRemove={onRemove} />
        </View>
      </ScrollView>

      {/* 지점 이름 정하기 */}
      <PointNameSheet
        visible={!!pending}
        order={points.length + 1}
        onCancel={() => setPending(null)}
        onSubmit={(name) => {
          if (pending) onAdd({ id: `p${Date.now()}`, position: pending, name });
          setPending(null);
        }}
      />
    </>
  );
}

/** 다른 로봇의 저장된 경로 (참고용) */
export type ReferenceRoute = { id: string; name: string; station: LatLng | null; points: PatrolPoint[] };

/** 지도 왼쪽 위 "Jubi 1 경로 참고 중 ⌄" 와 펼친 목록 (지도에 함께 볼 로봇) */
function ReferencePicker({
  references,
  current,
  open,
  onToggle,
  onPick,
}: {
  references: ReferenceRoute[];
  current: ReferenceRoute | undefined;
  open: boolean;
  onToggle: () => void;
  onPick: (id: string | null) => void;
}) {
  return (
    <View style={s.refWrap} pointerEvents="box-none">
      <Pressable
        style={s.refPill}
        onPress={onToggle}
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
      >
        <View style={s.refDot} />
        <Text variant="13-semibold">{current ? `${current.name} 경로 참고 중` : '다른 로봇 경로 안 보기'}</Text>
        <Text variant="13-semibold" color="textSub">
          {open ? '⌃' : '⌄'}
        </Text>
      </Pressable>
      {open ? (
        <View style={s.refMenu}>
          <Text variant="11-regular" color="textSub" style={s.refMenuTitle}>
            지도에 함께 볼 로봇
          </Text>
          <Pressable style={s.refItem} onPress={() => onPick(null)} accessibilityRole="radio">
            <View style={[s.refRing, !current ? s.refRingOn : null]} />
            <Text variant="14-semibold">안 보기</Text>
          </Pressable>
          {references.map((r) => {
            const empty = r.points.length === 0;
            const on = current?.id === r.id;
            return (
              <Pressable
                key={r.id}
                style={[s.refItem, on ? s.refItemOn : null]}
                onPress={() => onPick(r.id)}
                disabled={empty}
                accessibilityRole="radio"
                accessibilityState={{ selected: on, disabled: empty }}
              >
                <View style={[s.refRing, on ? s.refRingOn : null]} />
                <View style={s.flex}>
                  <Text variant="14-semibold" color={empty ? 'textDisabled' : 'text'}>
                    {r.name}
                  </Text>
                  <Text variant="11-regular" color={empty ? 'textDisabled' : 'textSub'}>
                    {empty ? '아직 경로 없음' : `지점 ${r.points.length}곳`}
                  </Text>
                </View>
                {on ? <Icon source={icons.checkBrand} size={16} /> : null}
              </Pressable>
            );
          })}
        </View>
      ) : null}
    </View>
  );
}

/* ---------- 5. 순서 ---------- */
export function StepOrder({
  bounds,
  area,
  points,
  recycle,
  onMove,
  onRemove,
}: {
  bounds: ParkBounds;
  area: ParkArea;
  points: PatrolPoint[];
  recycle: LatLng | null;
  onMove: (from: number, to: number) => void;
  onRemove: (i: number) => void;
}) {
  return (
    <ScrollView contentContainerStyle={{ paddingBottom: space[16] }}>
      {/* 지점 → 분리수거장 → 처음 지점으로 돌아오는 한 바퀴 */}
      <ParkMap
        style={s.mapBox}
        bounds={bounds}
        area={area}
        markers={routeMarkers(points, recycle)}
        route={loopPath(points, recycle)}
      />
      <InfoBar text="끌어서 순서를 바꿀 수 있어요" center />
      <View style={s.listHead}>
        <Text variant="17-bold">순찰 지점</Text>
        <Text variant="12-regular" color="textSub">
          {points.length}개 지점 · 약 {lapMinutes(points, recycle)}분
        </Text>
      </View>
      <View style={s.padX}>
        <PointList points={points} reorder onMove={onMove} onRemove={onRemove} stationFixed={!!recycle} />
      </View>
    </ScrollView>
  );
}

/* ---------- 6. 순찰 시간표 ---------- */
export function StepSchedule({ slots, onChange }: { slots: PatrolSlot[]; onChange: (s: PatrolSlot[]) => void }) {
  return (
    <ScrollView contentContainerStyle={[s.padTight, { paddingTop: space[16], paddingBottom: space[24] }]}>
      <ScheduleList slots={slots} onChange={onChange} />
    </ScrollView>
  );
}

/* ---------- 7. 완료 ---------- */
export function StepDone({
  park,
  points,
  recycle,
  slots,
}: {
  park: Park | null;
  points: PatrolPoint[];
  recycle: LatLng | null;
  slots: PatrolSlot[];
}) {
  const on = slots
    .filter((slot) => slot.on)
    .map((slot) => slot.time)
    .sort();
  const next = nextPatrolTime(slots);
  const rows: [string, string][] = [
    ['공원', park?.name ?? '-'],
    ['분리수거장', recycle ? '1곳' : '-'],
    ['순찰 지점', `${points.length}곳`],
    ['순서', points.map((p) => p.name).join(' → ') || '-'],
    ['한 바퀴', `약 ${lapMinutes(points, recycle)}분`],
    ['시간표', on.length ? `하루 ${on.length}번 · ${on.join(' ')}` : '꺼져 있어요'],
  ];
  return (
    <ScrollView contentContainerStyle={[s.padTight, { alignItems: 'center', paddingTop: 40, gap: 0 }]}>
      <View style={s.doneCircle}>
        <Icon source={icons.checkWhiteLg} size={40} />
      </View>
      <Text variant="18-bold" style={s.doneTitle}>
        순찰 경로를 저장했어요
      </Text>
      <Text variant="13-regular" color="textSub" style={s.doneBody}>
        {next ? `${next} 순찰부터 Jubi가 이 경로로 돌아요` : '시간표를 켜면 Jubi가 이 경로로 돌아요'}
      </Text>
      <View style={s.summary}>
        {rows.map(([k, v]) => (
          <View key={k} style={s.summaryRow}>
            <Text variant="13-regular" color="textSub">
              {k}
            </Text>
            <Text variant="13-regular" style={s.summaryValue}>
              {v}
            </Text>
          </View>
        ))}
      </View>
      <Text variant="13-regular" color="textSub" style={s.mt20}>
        {'지도 > 경로 편집에서 언제든 바꿀 수 있어요'}
      </Text>
    </ScrollView>
  );
}

const s = StyleSheet.create({
  flex: { flex: 1 },
  // 다른 로봇 경로 참고 (C-03 Jubi 2)
  refWrap: { position: 'absolute', left: space[12], top: space[12], gap: 6, maxWidth: 240 },
  refPill: {
    alignSelf: 'flex-start',
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: space[12],
    height: 34,
    borderRadius: radius.pill,
    backgroundColor: colors.card,
    ...softShadow,
  },
  refDot: { width: 8, height: 8, borderRadius: 4, backgroundColor: colors.textDisabled },
  refMenu: { backgroundColor: colors.card, borderRadius: 14, paddingVertical: space[8], ...softShadow },
  refMenuTitle: { paddingHorizontal: space[12], paddingBottom: space[4] },
  refItem: { flexDirection: 'row', alignItems: 'center', gap: space[8], paddingHorizontal: space[12], minHeight: 44 },
  refItemOn: { backgroundColor: colors.bgBrandSoft },
  refRing: { width: 10, height: 10, borderRadius: 5, borderWidth: 1.5, borderColor: colors.textDisabled },
  refRingOn: { backgroundColor: colors.textDisabled },
  flex1: { flex: 1 },
  // 분리수거장 단계: "로봇이 여기서 출발해 여기로 돌아와요"
  startEndNote: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space[8],
    paddingHorizontal: space[12],
    paddingVertical: 10,
    borderRadius: 12,
    backgroundColor: colors.bgDone,
  },
  textCol: { flex: 1, gap: 2 },
  textColLoose: { flex: 1, gap: 3 },
  flexMt8: { flex: 1, marginTop: space[8] },
  mt4: { marginTop: space[4] },
  mt20: { marginTop: space[20] },
  p12: { padding: space[12] },
  padX: { paddingHorizontal: layout.screenPadding },
  padTop: { paddingHorizontal: layout.screenPadding, paddingTop: space[12] },
  iconCol: { width: layout.touchMin, alignItems: 'center' },
  doneTitle: { marginTop: 22 }, // Figma 완료 화면 간격 (토큰 없음)
  doneBody: { marginTop: 18 },
  summaryValue: { flexShrink: 1, textAlign: 'right' },
  fill: { flex: 1 },
  mapBox: { height: MAP_HEIGHT },
  mapPlaceholder: { backgroundColor: colors.map, overflow: 'hidden', alignItems: 'center' },
  placeholderImage: { opacity: 0.35 },
  pad: { paddingHorizontal: space[24], paddingTop: space[24], paddingBottom: space[24], gap: space[16] },
  padTight: { paddingHorizontal: space[24], paddingTop: space[8] },
  guideCard: { backgroundColor: colors.card, borderRadius: radius[16], padding: space[16], gap: 14 },
  guideRow: { flexDirection: 'row', gap: space[12], alignItems: 'flex-start' },
  guideNum: {
    width: 28,
    height: 28,
    borderRadius: 14,
    backgroundColor: colors.bgBrandSoft,
    alignItems: 'center',
    justifyContent: 'center',
  },
  search: {
    marginTop: space[4],
    backgroundColor: colors.bgBrandSoft,
    borderRadius: radius[16],
    padding: space[16],
    flexDirection: 'row',
    alignItems: 'center',
    gap: space[12],
  },
  searchInputFilled: { fontFamily: typography['15-bold'].fontFamily },
  searchInput: {
    flex: 1,
    ...typography['15-regular'],
    color: colors.text,
    padding: 0,
    outlineStyle: 'none',
  } as object,
  results: { backgroundColor: colors.card, borderRadius: radius[16], maxHeight: 248, flexGrow: 0 },
  resultsContent: { padding: 6, gap: 2 },
  more: { alignItems: 'center', paddingVertical: space[12] },
  attribution: {
    position: 'absolute',
    left: space[8],
    bottom: space[8],
    backgroundColor: colors.card,
    borderRadius: 6,
    paddingHorizontal: 6,
    paddingVertical: 2,
    opacity: 0.9,
  },
  result: { flexDirection: 'row', alignItems: 'center', gap: space[12], padding: 10, borderRadius: 12 },
  pinCircle: {
    width: 36,
    height: 36,
    borderRadius: 18,
    backgroundColor: colors.bgBrandSoft,
    alignItems: 'center',
    justifyContent: 'center',
  },
  mapChip: {
    position: 'absolute',
    top: 120,
    alignSelf: 'center',
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    backgroundColor: colors.card,
    borderRadius: 8,
    paddingHorizontal: space[12],
    paddingVertical: space[8],
  },
  parkPinWrap: { position: 'absolute', alignSelf: 'center', alignItems: 'center', gap: 6 },
  parkPin: {
    width: 44,
    height: 44,
    borderRadius: 22,
    borderWidth: 3,
    borderColor: colors.card,
    backgroundColor: colors.brand,
    alignItems: 'center',
    justifyContent: 'center',
  },
  parkLabel: { backgroundColor: colors.card, borderRadius: 8, paddingHorizontal: space[8], paddingVertical: space[4] },
  legendCard: {
    backgroundColor: colors.card,
    borderRadius: radius[20],
    paddingHorizontal: space[12],
    paddingVertical: space[8],
    gap: space[4],
  },
  legendRow: { flexDirection: 'row', alignItems: 'center', gap: space[12], paddingVertical: 6 },
  legendRecycle: {
    width: 44,
    height: 44,
    borderRadius: 22,
    borderWidth: 3,
    borderColor: colors.card,
    backgroundColor: colors.done,
    alignItems: 'center',
    justifyContent: 'center',
  },
  legendPoint: {
    width: 32,
    height: 32,
    borderRadius: radius[16],
    borderWidth: 3,
    borderColor: colors.card,
    backgroundColor: colors.brand,
    alignItems: 'center',
    justifyContent: 'center',
  },
  divider: { height: 1, backgroundColor: colors.border },
  listHead: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: space[24],
    paddingTop: space[20],
    paddingBottom: space[12],
  },
  doneCircle: {
    width: 72,
    height: 72,
    borderRadius: 36,
    backgroundColor: colors.done,
    alignItems: 'center',
    justifyContent: 'center',
  },
  summary: {
    alignSelf: 'stretch',
    marginTop: space[24],
    backgroundColor: colors.card,
    borderRadius: radius[16],
    padding: space[16],
    gap: space[16],
  },
  summaryRow: { flexDirection: 'row', justifyContent: 'space-between', gap: space[16] },
});
