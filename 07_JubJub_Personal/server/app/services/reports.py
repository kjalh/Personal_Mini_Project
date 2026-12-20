"""공원의 일일 보고를 만들어요. 하위관리자 조회, 총관리자 조회, 수동·주기 실행이 같은 함수를 써요.

주기 실행과 총관리자 수동 실행은 보고를 만든 뒤 공원 하위관리자에게 "일일 보고" 알림을 보내요.
"""

from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent import daily_report, logbook, tracing
from app.agent.stats import KST, collect_report
from app.core.errors import AppError
from app.models import DailyReport, Notification, Park, User
from app.services.auth import require_super_admin
from app.services.notifications import enqueue_notification
from app.services.patrol import _park


def get_daily_report(db: Session, user: User, day: date) -> dict:
    """하위관리자가 자기 공원 보고를 봐요."""
    return park_report(db, _park(db, user).id, day)


def get_park_report(db: Session, user: User, park_id: int, day: date) -> dict:
    """총관리자가 공원 하나의 보고를 봐요. 하위관리자가 보는 것과 같은 보고예요."""
    require_super_admin(user)
    return park_report(db, _approved_park(db, park_id).id, day)


def run_daily_report(db: Session, user: User, park_id: int, day: date | None) -> dict:
    """총관리자가 보고를 바로 다시 만들어요 (시연용). 저장된 보고가 있어도 새로 만들어요."""
    require_super_admin(user)
    park = _approved_park(db, park_id)
    day = day or datetime.now(KST).date()
    _check_not_future(day)
    return make_report(db, park.id, day, trigger="manual", notify=True)


def park_report(db: Session, park_id: int, day: date) -> dict:
    """조회할 때 보고예요. 저장된 보고의 숫자가 지금과 같으면 그대로 쓰고, 아니면 새로 만들어요.

    오늘은 하루가 안 끝나서 조회만으로는 새로 만들지 않아요 (저장본이 없거나 숫자가 바뀌면 템플릿 문장).
    오늘 보고는 주기 실행(AGENT_DAILY_REPORT_AT)이나 수동 실행이 만들어요.
    """
    _check_not_future(day)
    stats = collect_report(db, park_id, day)
    saved = _saved(db, park_id, day)
    if saved and saved.metrics == stats:
        return daily_report.build_daily_report(stats, day, saved.summary, saved.check_points)
    if day == datetime.now(KST).date():
        return daily_report.build_daily_report(stats, day, summary=None, check_points=[])
    return make_report(db, park_id, day, trigger="manual", stats=stats)


def make_report(
    db: Session, park_id: int, day: date, *, trigger: str, stats: dict | None = None, notify: bool = False
) -> dict:
    """기록을 모아 요약 문장(GPT, 실패하면 템플릿)을 만들고 저장해요. 판단 로그에 실행으로 남아요.

    notify면 하위관리자에게 알림도 보내요 (보고 저장과 같이 확정돼요). 조회하다 만든 지난 날 보고는 알리지 않아요.
    """
    stats = stats if stats is not None else collect_report(db, park_id, day)
    saved = _saved(db, park_id, day)
    run = logbook.start_run(db, kind="daily_report", trigger=trigger, park_id=park_id)
    with tracing.trace_run(db, run):
        try:
            # agent step : 기록 수집
            logbook.add_step(
                db,
                run,
                step_type="collect",
                title=f"{day} 기록을 모았어요",
                output={
                    "pickups": stats["pickups"],
                    "failed": stats["failed"],
                    "patrols": stats["patrols"],
                    "errors": len(stats["errors"]),
                },
            )

            # 요약 문장
            text = daily_report.llm_report_text(stats)
            if text is not None:
                summary, check_points, source = text.summary, text.check_points, "llm"
            else:
                summary, check_points, source = daily_report.template_summary(stats), [], "template"

            # agent step : 요약 문장
            logbook.add_step(
                db,
                run,
                step_type="report",
                title="GPT로 요약 문장을 만들었어요" if source == "llm" else "템플릿으로 요약 문장을 만들었어요",
                output={"source": source, "check_points": len(check_points)},
            )

            if saved is None:
                db.add(
                    DailyReport(
                        park_id=park_id,
                        report_date=day,
                        metrics=stats,
                        summary=summary,
                        source=source,
                        check_points=check_points,
                        run_id=run.id,
                    )
                )
            else:
                saved.metrics = stats
                saved.summary = summary
                saved.source = source
                saved.check_points = check_points
                saved.run_id = run.id

            if notify:
                _notify(db, park_id, day, summary)

            logbook.finish_run(db, run, f"{day} 일일 보고를 만들었어요")

        except SQLAlchemyError as exc:
            db.rollback()
            logbook.fail_run(db, run, "보고서를 저장하지 못했어요")
            raise AppError(
                503, "보고서를 저장하지 못했어요. 잠시 후 다시 시도해 주세요", code="report_unavailable"
            ) from exc
        except Exception:
            logbook.fail_run(db, run, "일일 보고를 만들다 실패했어요")
            raise
    return daily_report.build_daily_report(stats, day, summary, check_points)


def _notify(db: Session, park_id: int, day: date, summary: str) -> None:
    """공원 하위관리자에게 일일 보고 알림을 보내요. 앱은 daily_report 종류를 일일 보고 알림으로 보여 줘요."""
    park = db.get(Park, park_id)
    enqueue_notification(
        db,
        Notification(
            user_id=park.user_id,
            recipient_role="manager",
            park_id=park.id,
            notification_type="daily_report",
            title=f"{day.month}월 {day.day}일 일일 보고",
            body=summary,
        ),
    )


def _saved(db: Session, park_id: int, day: date) -> DailyReport | None:
    return db.scalar(select(DailyReport).where(DailyReport.park_id == park_id, DailyReport.report_date == day))


def _check_not_future(day: date) -> None:
    if day > datetime.now(KST).date():
        raise AppError(400, "아직 오지 않은 날의 보고는 볼 수 없어요", code="report_date_in_future")


def _approved_park(db: Session, park_id: int) -> Park:
    park = db.get(Park, park_id)
    if park is None or park.status != "approved":
        raise AppError(404, "선택한 공원을 찾을 수 없어요", code="park_not_found")
    return park
