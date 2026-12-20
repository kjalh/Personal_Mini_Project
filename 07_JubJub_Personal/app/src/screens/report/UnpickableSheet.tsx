// A-10 보고 - 처리 못 한 일: 줍지 못한 쓰레기를 누르면 그 기간에 못 주운 것을 모두 보여 줘요. 한 줄을 누르면 탐지 사진을 펼쳐요.
import { Image } from 'expo-image';
import { useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import type { ReportUnpickable } from '@/api/reports';
import { getDetectionPhoto } from '@/api/robotProtocol';
import { BottomSheet, Button, Icon, Text } from '@/components';
import { useApi } from '@/hooks/useApi';
import { useUnpickableList } from '@/hooks/useUnpickableList';
import { icons } from '@/icons';
import { MATERIAL_LABEL } from '@/screens/map/MapSheet';
import { colors, radius, space } from '@/theme';
import { reasonText } from '@/utils/robotText';

import { reportWhen } from './reportTime';

/** 펼쳤을 때만 사진 주소를 받아요 (주소는 잠깐만 유효해요) */
function Photo({ id }: { id: string }) {
  const { data, loading } = useApi(() => getDetectionPhoto(id).catch(() => null), [id]);
  return (
    <View style={s.photo}>
      {data?.url ? (
        <Image source={{ uri: data.url }} style={s.photoImage} contentFit="cover" accessibilityLabel="탐지 사진" />
      ) : (
        <Text variant="12-regular" color="textSub">
          {loading ? '사진을 불러오고 있어요…' : '사진이 없어요'}
        </Text>
      )}
    </View>
  );
}

function Row({ d, open, onToggle }: { d: ReportUnpickable; open: boolean; onToggle: () => void }) {
  const material = MATERIAL_LABEL[d.material] ?? d.material;
  return (
    <Pressable
      style={({ pressed }) => [s.row, pressed ? s.pressed : null]}
      onPress={onToggle}
      accessibilityRole="button"
      accessibilityState={{ expanded: open }}
      accessibilityHint={open ? '사진을 접어요' : '사진을 펼쳐요'}
    >
      <View style={s.line}>
        <Icon source={icons.reportHand} size={20} />
        <View style={s.body}>
          <View style={s.head}>
            <Text variant="14-bold" style={s.flex}>
              {material}
            </Text>
            <Text variant="11-regular" color="textSub">
              {reportWhen(d.detectedAt)}
            </Text>
          </View>
          <Text variant="12-regular" color="textSub" lineHeight="loose">
            {d.robotName} · {open ? '사진 접기' : '사진 보기'}
          </Text>
          <Text variant="12-regular" lineHeight="loose">
            이유: {reasonText(d.reason)}
          </Text>
        </View>
      </View>
      {open ? <Photo id={d.id} /> : null}
    </Pressable>
  );
}

/** 열릴 때만 그려서, 열 때마다 새로 불러와요 */
export function UnpickableSheet({
  from,
  to,
  rangeLabel,
  onClose,
}: {
  from: Date;
  to: Date;
  rangeLabel: string;
  onClose: () => void;
}) {
  const { data, error, loading, reload } = useUnpickableList(from, to);
  const [openId, setOpenId] = useState<string | null>(null);

  return (
    <BottomSheet
      visible
      title="줍지 못한 쓰레기"
      description={data && !loading ? `${rangeLabel} · ${data.length}개` : rangeLabel}
      onClose={onClose}
    >
      {error ? (
        <View style={s.gap}>
          <Text variant="13-regular" color="error">
            {error.message}
          </Text>
          <Button label="다시 불러오기" variant="soft" onPress={reload} />
        </View>
      ) : loading || !data ? (
        <Text variant="13-regular" color="textSub">
          탐지 기록을 불러오고 있어요…
        </Text>
      ) : data.length === 0 ? (
        <Text variant="13-regular" color="textSub">
          이 기간에 줍지 못한 쓰레기가 없어요
        </Text>
      ) : (
        <View style={s.gap}>
          {data.map((d) => (
            <Row
              key={d.id}
              d={d}
              open={openId === d.id}
              onToggle={() => setOpenId((id) => (id === d.id ? null : d.id))}
            />
          ))}
        </View>
      )}
      <Button label="닫기" variant="soft" onPress={onClose} />
    </BottomSheet>
  );
}

const s = StyleSheet.create({
  flex: { flex: 1 },
  gap: { gap: space[8] },
  row: {
    gap: space[12],
    padding: space[16],
    borderRadius: radius[16],
    backgroundColor: colors.bg,
  },
  pressed: { opacity: 0.7 },
  line: { flexDirection: 'row', gap: space[12] },
  body: { flex: 1, gap: 4 },
  head: { flexDirection: 'row', alignItems: 'center', gap: space[8] },
  photo: {
    aspectRatio: 4 / 3,
    borderRadius: 12,
    overflow: 'hidden',
    backgroundColor: colors.bgPhoto,
    alignItems: 'center',
    justifyContent: 'center',
  },
  photoImage: { width: '100%', height: '100%' },
});
