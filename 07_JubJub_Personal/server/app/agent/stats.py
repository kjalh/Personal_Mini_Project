from collections import Counter
from datetime import UTC, date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Detection, PatrolPoint, RobotError, RobotTask, RobotTaskPoint
from app.services.parks import distance_meters

KST = timezone(timedelta(hours=9))
MATERIALS = ("plastic", "can", "glass", "general")
HOURS = range(0, 24, 2)  # 2시간 간격
NEAR_POINT_METERS = 30  # 순찰지점 반경
# 순찰 결과. running은 아직 진행 중(DB에서는 null)
PATROL_RESULTS = ("completed", "stopped", "aborted", "missed", "running")


def utc(value: datetime) -> datetime:
    """DB에서 꺼낸 시각을 UTC로 맞춰요. SQLite(테스트)는 시간대 없이 UTC 값을 돌려줘서 UTC를 붙여요."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def day_range_kst(day: date) -> tuple[datetime, datetime]:
    """그날 0시~다음날 0시 (한국 시간)를 UTC로 돌려줘요."""
    start = datetime.combine(day, time(0, 0), tzinfo=KST).astimezone(UTC)
    end = start + timedelta(days=1)

    return (start, end)


def collect_day(db: Session, park_id: int, day: date) -> dict:
    """그날 공원의 기록을 숫자로 모아요."""
    start, end = day_range_kst(day)

    rows = db.scalars(
        select(Detection)
        .where(Detection.park_id == park_id, Detection.detected_at >= start, Detection.detected_at < end)
        .order_by(Detection.detected_at)
    ).all()

    # 수거 성공/실패
    collected = [d for d in rows if d.pickup_result == "collected"]
    failed = [d for d in rows if d.pickup_result == "failed"]
    # 수거율
    attempted = len(collected) + len(failed)
    success_rate = 0.0 if attempted == 0 else round(len(collected) / attempted * 100, 1)

    # 재질별
    counts = Counter([d.material for d in collected])  # 수집 성공한 것 중
    by_material = {m: counts[m] for m in MATERIALS}

    # 2시간별 집계
    hourly_times = [utc(d.detected_at).astimezone(KST).hour // 2 * 2 for d in collected]  # 수집 성공했을 때의 시간
    hour_counts = Counter(hourly_times)
    by_hour = [{"range": f"{h:02d}–{h + 2:02d}", "count": hour_counts[h]} for h in HOURS]

    # 지점별 집계
    points = db.scalars(
        select(PatrolPoint).where(PatrolPoint.park_id == park_id, PatrolPoint.deleted_at.is_(None))
    ).all()

    best_points = []
    for row in rows:
        best = None
        best_val = float("inf")

        for point in points:
            distance = distance_meters(row.lat, row.lng, point.lat, point.lng)
            if distance < best_val:
                best = point
                best_val = distance
        if best_val <= NEAR_POINT_METERS:
            best_points.append(best.id)
    outside = len(rows) - len(best_points)  # 순찰 지점 부근이 아닌 곳에서 탐지된 쓰레기 수
    point_counts = Counter(best_points)
    by_point = sorted(
        [{"point_id": p.id, "name": p.name, "count": point_counts[p.id]} for p in points],
        key=lambda x: x["count"],
        reverse=True,
    )

    # 순찰 횟수
    tasks = db.scalars(
        select(RobotTask).where(RobotTask.park_id == park_id, RobotTask.started_at >= start, RobotTask.started_at < end)
    ).all()
    patrols = [t for t in tasks if t.task_type == "patrol"]
    station_moves = [t for t in tasks if t.task_type == "station_move"]

    results = [t.result if t.result is not None else "running" for t in patrols]
    result_counter = Counter(results)
    by_result = {r: result_counter[r] for r in PATROL_RESULTS}

    # 건너뛴 지점들
    patrol_ids = [t.id for t in patrols]
    skipped_points = db.scalars(
        select(RobotTaskPoint)
        .where(
            RobotTaskPoint.task_id.in_(patrol_ids),
            RobotTaskPoint.result == "skipped",
        )
        .order_by(RobotTaskPoint.occurred_at)
    ).all()
    point_names = {p.id: p.name for p in points}

    skipped_points_info = [
        {
            "point_id": p.point_id,
            "name": point_names.get(p.point_id, "삭제된 지점"),
            "reason": p.reason,
            "time": utc(p.occurred_at).astimezone(KST).strftime("%H:%M:%S"),
        }
        for p in skipped_points
    ]

    # 순찰 중 발생한 에러
    errors = db.scalars(
        select(RobotError)
        .where(
            RobotError.park_id == park_id,
            RobotError.occurred_at >= start,
            RobotError.occurred_at < end,
        )
        .order_by(RobotError.occurred_at)
    ).all()
    error_info = [
        {
            "code": e.code,
            "action": e.action,
            "detail": e.detail,
            "time": utc(e.occurred_at).astimezone(KST).strftime("%H:%M:%S"),
        }
        for e in errors
    ]

    # 못 주운 쓰레기
    failed_pickups = [
        {
            "material": d.material,
            "reason": d.pickup_fail_reason or "사유 없음",
            "lat": d.lat,
            "lng": d.lng,
            "time": utc(d.detected_at).astimezone(KST).strftime("%H:%M:%S"),
        }
        for d in failed
    ]

    return {
        "pickups": len(collected),
        "failed": len(failed),
        "pick_success_rate": success_rate,
        "by_material": by_material,
        "hourly": by_hour,
        "by_point": by_point,
        "outside_points": outside,
        "patrols": len(patrols),
        "station_visits": len(station_moves),
        "patrol_results": by_result,
        "skipped_points": skipped_points_info,
        "errors": error_info,
        "failed_pickups": failed_pickups,
    }


# 일일 보고에서 비교할 날: 전날, 지난주 같은 요일
COMPARE_DAYS = {"yesterday": 1, "last_week": 7}


def collect_report(db: Session, park_id: int, day: date) -> dict:
    """일일 보고용 집계예요. 그날 숫자(collect_day)에 전날·지난주 같은 요일과의 비교(compare)를 더해요."""
    stats = collect_day(db, park_id, day)
    stats["compare"] = {
        name: compare_day(stats, collect_day(db, park_id, day - timedelta(days=days)), day - timedelta(days=days))
        for name, days in COMPARE_DAYS.items()
    }
    return stats


def compare_day(stats: dict, before: dict, before_day: date) -> dict:
    """그날과 비교할 날의 주요 숫자 차이를 코드가 계산해요. LLM은 이 값을 그대로 옮겨 쓰기만 해요."""
    return {
        "date": before_day.isoformat(),
        "patrols": _change(stats["patrols"], before["patrols"]),
        "pickups": _change(stats["pickups"], before["pickups"]),
        "failed": _change(stats["failed"], before["failed"]),
        "errors": _change(len(stats["errors"]), len(before["errors"])),
        "by_material": {m: _change(stats["by_material"][m], before["by_material"][m]) for m in MATERIALS},
    }


def _change(now: int, before: int) -> dict:
    """before: 비교할 날 값, diff: 차이(양수), trend: 증가·감소·같음, rate: 변화율(%, 비교할 날이 0이면 None)."""
    trend = "증가" if now > before else "감소" if now < before else "같음"
    rate = round(abs(now - before) / before * 100, 1) if before else None
    return {"before": before, "diff": abs(now - before), "trend": trend, "rate": rate}
