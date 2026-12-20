// W-05 지도 금지구역: 지도 그림 위에 금지구역 사각형을 겹쳐 그려요.
import type { Keepout, SlamMap } from '../api/admin';
import { toPixels } from '../utils/keepout';

type Props = {
  map: Pick<SlamMap, 'name' | 'resolution' | 'origin' | 'width' | 'height'>;
  /** 금지구역 없이 지도만 그린 그림 (object URL). 아직 없으면 회색 바탕만 보여요. */
  imageUrl?: string;
  /** 칠해서 보여 줄 금지구역 */
  selected?: Keepout;
  /** 번호를 붙여 점선으로 보여 줄 자동 후보. 에이전트 설명의 번호가 이 순서예요. */
  auto?: Keepout;
  showNumbers: boolean;
};

export function KeepoutMap({ map, imageUrl, selected, auto, showNumbers }: Props) {
  const outline = showNumbers && auto ? auto : undefined;
  return (
    // 세로로 긴 지도도 화면 높이(58vh) 안에 들어오게 폭을 줄여요
    <div
      className="ko-map"
      style={{
        aspectRatio: `${map.width} / ${map.height}`,
        width: `min(100%, calc(58vh * ${map.width} / ${map.height}))`,
      }}
    >
      {imageUrl ? <img src={imageUrl} alt={`${map.name} 지도`} /> : null}
      <svg viewBox={`0 0 ${map.width} ${map.height}`} preserveAspectRatio="none" aria-hidden="true">
        {selected?.rects.map((rect, i) => (
          <rect key={`s${i}`} className="ko-zone" {...toPixels(rect, map)} />
        ))}
        {outline?.rects.map((rect, i) => {
          const box = toPixels(rect, map);
          return (
            <g key={`a${i}`}>
              <rect className="ko-candidate" {...box} />
              <text className="ko-number" x={box.x + 1.5} y={box.y + 6}>
                {i + 1}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
