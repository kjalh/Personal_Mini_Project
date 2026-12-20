import json
import logging
import re
from datetime import date

from pydantic import BaseModel

from app.agent.llm import ask_json

MATERIAL_LABELS = {"plastic": "페트", "can": "캔", "glass": "유리", "general": "일반"}
ERROR_LABELS = {
    "path_blocked": "길이 막힘",
    "pick_failed_repeatedly": "줍기 반복 실패",
    "low_battery": "배터리 부족",
    "return_failed": "복귀 실패",
    "device_failure": "장치 고장",
}
NUMBER = re.compile(r"\d+(?:\.\d+)?")
HANGUL = re.compile(r"[가-힣]")
# 로봇이 보내는 건너뛴 지점·줍기 실패 사유 코드 (로봇-서버 문서 4-2·4-4, 로봇 코드)
REASON_LABELS = {
    "navigation_failed": "길을 찾지 못함",
    "blocked": "길이 막힘",
    "path_blocked": "길이 막힘",
    "grasp_failed": "집지 못함",
    "unreachable": "닿지 않는 곳",
}
# 로봇 오류 설명(detail)에 자주 오는 영어 문장
DETAIL_LABELS = {
    "navigation to home failed twice": "분리수거장 복귀 2번 실패",
    "patrol failed": "순찰 중 문제 발생",
}
SENSOR_LABELS = {"pose": "위치", "lidar": "라이다", "camera": "카메라", "battery": "배터리"}
NO_DATA = re.compile(r"no data:\s*(.*)", re.IGNORECASE)
BATTERY = re.compile(r"battery_voltage\s*=\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
REPORT_INSTRUCTIONS = """\
당신은 공원 쓰레기 수거 로봇의 하루 운영 기록을 공원 관리자에게 알려 주는 보고 담당이에요.
관리자는 휴대폰 앱에서 이 보고를 보고, 오늘 어땠는지 파악하고 현장에서 확인할 일을 찾아요.

입력은 그날(한국 시간) 기록을 집계한 JSON이에요. 키의 뜻:
- pickups: 주운 쓰레기 수. failed: 줍기를 시도했지만 실패한 수
- pick_success_rate: 줍기 성공률(%). 시도한 것만 기준이에요
- by_material: 주운 쓰레기 종류별 수 (plastic=페트, can=캔, glass=유리, general=일반)
- hourly: 2시간 단위 시간대별로 주운 수 (한국 시간)
- by_point: 순찰 지점별로 발견한 쓰레기 수 (지점 30m 안, 못 주운 것 포함, 많은 순)
- outside_points: 어느 순찰 지점에서도 30m 넘게 떨어진 곳에서 발견한 수
- patrols: 그날 시작한 순찰 수. patrol_results에 결과별 수가 있어요
  (completed=끝까지 돎, stopped=관리자가 중지, aborted=로봇이 중단, missed=시작하지 못함, running=진행 중)
- station_visits: 분리수거장에 다녀온 수
- skipped_points: 순찰 중 건너뛴 지점과 사유, 시각
- errors: 로봇 오류 (path_blocked=길이 막힘, pick_failed_repeatedly=줍기 반복 실패, low_battery=배터리 부족,
  return_failed=복귀 실패, device_failure=장치 고장), 그 뒤 로봇의 행동(returning=복귀, stopped=멈춤), 설명, 시각
- failed_pickups: 줍지 못한 쓰레기의 종류, 사유, 시각
- compare: 비교할 날과의 차이. yesterday=전날, last_week=지난주 같은 요일.
  항목(patrols, pickups, failed, errors, by_material의 종류별)마다 before=비교할 날 값, diff=차이,
  trend=증가·감소·같음, rate=변화율(%, 비교할 날이 0이면 null)

작성 규칙:
- 해요체로, 짧고 쉽게 써요. 마크다운, 이모지, 영어 키 이름은 쓰지 않아요.
- 숫자는 입력에 있는 값을 그대로만 써요. 더하거나 빼거나 비율을 새로 계산하지 않아요.
- 입력에 없는 사실은 추측해서 쓰지 않아요. 좌표나 ID는 쓰지 않아요.
- summary: 하루를 2~3문장으로 요약해요. 첫 문장은 순찰 결과, 둘째 문장은 수거 결과,
  셋째 문장은 가장 눈에 띄는 점 하나만 써요.
- check_points: 관리자가 현장에서 확인하거나 할 일을 한 문장씩, 중요한 순서로 최대 3개 써요.
  지점 이름, 시각, 사유를 넣어 구체적으로 써요. summary와 같은 말을 되풀이하지 않아요.
  확인할 일이 없으면 빈 목록으로 둬요.
  형식: 언제·어디서 무슨 일이 있었는지 한 문장, 관리자가 할 일 한 문장.
  예: "14시 5분에 정문을 사람이 많아 건너뛰었어요. 그 시간대 정문 주변을 살펴봐 주세요."
- 기록이 하나도 없는 날은 summary에 기록이 없다고 한 문장만 쓰고 check_points는 비워요.
- 시각은 '14시 5분'처럼 시와 분만 써요.
- 비교는 눈에 띄게 달라진 것만 써요. summary 셋째 문장이나 check_points에 넣을 수 있어요.
  "전날보다 4개 더 주웠어요", "캔이 지난주 같은 요일보다 40% 늘었어요"처럼 diff·rate를 그대로 써요.
  비교할 날에 순찰 기록이 없으면(patrols의 before가 0) 그 날과는 비교하지 않아요.
"""

logger = logging.getLogger(__name__)


class ReportText(BaseModel):
    summary: str  # 하루 요약 2~3문장
    check_points: list[str]  # 관리자가 확인할 것 (0~3개)


def _numbers_in(value) -> set[float]:
    """stats 안의 숫자를 모두 모아요. 글자 속 숫자("14:05:10"의 14, 5, 10)도 포함해요."""
    if isinstance(value, bool):  # True/False는 숫자로 치지 않아요
        return set()  # (파이썬에서 bool은 int의 한 종류라 먼저 걸러요)
    if isinstance(value, (int, float)):
        return {float(value)}
    if isinstance(value, str):
        return {float(n) for n in NUMBER.findall(value)}
    if isinstance(value, dict):
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return set()  # None 등은 숫자 없음
    found = set()
    for child in children:
        found |= _numbers_in(child)
    return found


def _unknown_numbers(text: ReportText, allowed: set[float]) -> list[str]:
    """GPT 문장에 나온 숫자 중 입력에 없는 것을 돌려줘요. 빈 목록이면 통과예요."""
    sentences = [text.summary, *text.check_points]  # summary + check_points를 한 목록으로
    return [n for s in sentences for n in NUMBER.findall(s) if float(n) not in allowed]


def llm_report_text(stats: dict) -> ReportText | None:
    data = json.dumps(stats, ensure_ascii=False)
    text = ask_json(REPORT_INSTRUCTIONS, data, ReportText)

    if text is None:
        return None

    unknown = _unknown_numbers(text, _numbers_in(stats))

    if unknown:
        logger.warning("LLM 문장에 입력에 없는 숫자가 있어 템플릿을 써요: %s", unknown)
        return None

    return text


def template_summary(stats: dict) -> str:
    """그날 숫자로 한두 문장 요약을 만들어요. LLM이 없거나 실패해도 이 문장을 써요."""
    attempted = stats["pickups"] + stats["failed"]
    if stats["patrols"] == 0 and attempted == 0:
        return "오늘은 순찰 기록이 없어요."

    parts = []
    if attempted == 0:
        parts.append(f"오늘은 {stats['patrols']}번 순찰했고, 쓰레기는 발견하지 못했어요.")
    else:
        parts.append(
            f"오늘은 {stats['patrols']}번 순찰하며 쓰레기 {stats['pickups']}개를 주웠어요"
            f"(성공률 {stats['pick_success_rate']}%)."
        )
    if stats["station_visits"] > 0:
        parts.append(f"분리수거장에 {stats['station_visits']}번 다녀왔어요.")
    if stats["by_point"] and stats["by_point"][0]["count"] > 0:
        top = stats["by_point"][0]
        parts.append(f"{top['name']}에서 쓰레기가 가장 많았어요({top['count']}개).")
    if stats["outside_points"] > 0:
        parts.append(f"순찰 지점에서 먼 곳에서도 {stats['outside_points']}개를 발견했어요.")
    parts.extend(_compare_sentence(stats))

    return " ".join(parts)


def _compare_sentence(stats: dict) -> list[str]:
    """전날도 순찰했으면 주운 수를 전날과 비교하는 문장 하나를 돌려줘요. 비교 자료가 없으면 빈 목록이에요."""
    yesterday = stats.get("compare", {}).get("yesterday")
    if not yesterday or yesterday["patrols"]["before"] == 0:
        return []
    pickups = yesterday["pickups"]
    if pickups["trend"] == "같음":
        return ["주운 수는 전날과 같아요."]
    more = "더" if pickups["trend"] == "증가" else "덜"
    return [f"전날보다 {pickups['diff']}개 {more} 주웠어요."]


def _more(items: list, unit: str) -> str:
    """두 개 이상이면 ' 외 N개'를 붙여요."""
    return f" 외 {len(items) - 1}{unit}" if len(items) > 1 else ""


def reason_label(value: str | None) -> str:
    """로봇이 보낸 사유를 화면 문구로 바꿔요. 한글은 그대로 두고, 모르는 영어 코드는 내보내지 않아요."""
    text = (value or "").strip()
    if not text:
        return "사유 없음"
    if text in REASON_LABELS:
        return REASON_LABELS[text]
    return text if HANGUL.search(text) else "사유 미상"


def detail_label(value: str | None) -> str | None:
    """로봇 오류 설명을 화면 문구로 바꿔요. 아는 모양만 한글로 바꾸고, 모르는 영어 문장은 빼요(None)."""
    text = (value or "").strip()
    if not text:
        return None
    if HANGUL.search(text):
        return text
    if text.lower() in DETAIL_LABELS:
        return DETAIL_LABELS[text.lower()]
    if match := NO_DATA.fullmatch(text):
        names = [SENSOR_LABELS.get(name.strip().lower()) for name in match.group(1).split(",")]
        known = [name for name in names if name]
        return "신호 없음: " + "·".join(known) if known else "센서 신호 없음"
    if match := BATTERY.fullmatch(text):
        return f"배터리 {match.group(1)}V"
    return None


def build_unresolved(stats: dict) -> list[dict]:
    """관리자가 확인해야 할 것(못 주운 쓰레기·로봇 오류·건너뛴 지점)을 앱 카드 모양으로 만들어요.

    카드 하나에 첫 번째 기록을 보여 주고, 나머지는 '외 N개'로 줄여요. 없는 종류는 넣지 않아요.
    """
    cards = []

    failed = stats["failed_pickups"]
    if failed:
        first = failed[0]
        material = MATERIAL_LABELS.get(first["material"], first["material"])
        cards.append(
            {
                "kind": "unpickable",
                "title": f"줍지 못한 쓰레기 {len(failed)}개",
                "body": f"{first['time']} {material} · {reason_label(first['reason'])}{_more(failed, '개')}",
            }
        )

    errors = stats["errors"]
    if errors:
        first = errors[0]
        label = ERROR_LABELS.get(first["code"], first["code"])
        detail = detail_label(first["detail"])
        detail = f" · {detail}" if detail else ""
        cards.append(
            {
                "kind": "robotError",
                "title": f"로봇 오류 {len(errors)}번",
                "body": f"{first['time']} {label}{detail}{_more(errors, '번')}",
            }
        )

    skipped = stats["skipped_points"]
    if skipped:
        first = skipped[0]
        cards.append(
            {
                "kind": "missedPoint",
                "title": f"돌지 못한 순찰 지점 {len(skipped)}곳",
                "body": f"{first['time']} {first['name']} · {reason_label(first['reason'])}{_more(skipped, '곳')}",
            }
        )

    return cards


def build_daily_report(
    stats: dict, day: date, summary: str | None = None, check_points: list[str] | None = None
) -> dict:
    """collect_day 결과를 앱 DailyReport 모양(snake_case)으로 바꿔요. camelCase는 스키마에서 바꿔요."""
    return {
        "date": day.isoformat(),
        "summary": summary or template_summary(stats),
        "pickups": stats["pickups"],
        "pick_success_rate": stats["pick_success_rate"],
        "patrols": stats["patrols"],
        "station_visits": stats["station_visits"],
        "by_material": [{"material": m, "count": n} for m, n in stats["by_material"].items()],
        "hourly": stats["hourly"],
        "unresolved": build_unresolved(stats),
        "check_points": check_points or [],
    }
