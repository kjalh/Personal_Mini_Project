// A-10 보고 목록에서 쓰는 시각 표기

const DAYS = ['일', '월', '화', '수', '목', '금', '토'];
const p = (n: number) => String(n).padStart(2, '0');

/** '11.30 (일) 10:40' */
export function reportWhen(iso: string) {
  const d = new Date(iso);
  return `${p(d.getMonth() + 1)}.${p(d.getDate())} (${DAYS[d.getDay()]}) ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** '10:40' */
export function reportHhmm(iso: string) {
  const d = new Date(iso);
  return `${p(d.getHours())}:${p(d.getMinutes())}`;
}
