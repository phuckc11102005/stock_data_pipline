"""Airflow DAG 2: 09:00 AM ICT HOSE Morning Briefing (Mon-Fri).

Schedule: `0 9 * * 1-5` (Asia/Ho_Chi_Minh), right before HOSE ATO opening.
Flow: ensure_latest_data >> send_morning_briefing
"""

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pendulum
from airflow import DAG
from airflow.operators.python import PythonOperator
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

try:
    from orchestration.dags.callbacks import notify_dag_failure
except ImportError:
    from callbacks import notify_dag_failure  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

LOCAL_TZ = pendulum.timezone("Asia/Ho_Chi_Minh")
ICT_FIXED_TZ = timezone(timedelta(hours=7))
MAX_STALE_CALENDAR_DAYS: int = 4

DEFAULT_ARGS: dict[str, Any] = {
    "owner": "data-engineering",
    "depends_on_past": False,
    "retries": 3,
    "retry_delay": timedelta(minutes=2),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(minutes=10),
    "on_failure_callback": notify_dag_failure,
}


def ensure_latest_gold_data(
    engine: Engine | None = None,
    reference_date: date | None = None,
    max_stale_days: int = MAX_STALE_CALENDAR_DAYS,
) -> dict[str, Any]:
    """Ensure Gold DB contains recent HOSE session data before 09:00 AM briefing.

    If stock_indicators is empty or older than `max_stale_days` (default 4 calendar
    days to tolerate Fri -> Mon weekends cleanly), triggers catch-up Bronze -> Silver -> Gold.
    """
    from config.settings import settings

    db_engine = engine or create_engine(settings.postgres_url, pool_pre_ping=True)
    today_ict = reference_date or datetime.now(ICT_FIXED_TZ).date()

    with db_engine.connect() as conn:
        latest_raw = conn.execute(text("SELECT MAX(timestamp) FROM stock_indicators")).scalar()

    latest_date: date | None = None
    if isinstance(latest_raw, datetime):
        latest_date = latest_raw.date()
    elif isinstance(latest_raw, date):
        latest_date = latest_raw
    elif latest_raw is not None:
        latest_date = date.fromisoformat(str(latest_raw)[:10])

    if latest_date is not None and (today_ict - latest_date).days <= max_stale_days:
        logger.info(
            "Dữ liệu Gold HOSE đã sẵn sàng cho bản tin sáng | latest_session=%s",
            latest_date.isoformat(),
        )
        return {"refreshed": False, "latest_session": latest_date.isoformat()}

    logger.warning(
        "Dữ liệu Gold HOSE trống hoặc cũ (latest=%s, today=%s) — tự động kéo bổ sung.",
        latest_date,
        today_ict,
    )
    from ingestion.run_ingestion import run_ingestion
    from processing.run_gold import run_gold
    from processing.run_silver import run_silver

    run_ingestion()
    run_silver()
    run_gold()
    return {
        "refreshed": True,
        "previous_latest": latest_date.isoformat() if latest_date else None,
    }


def _task_ensure_latest_data(**_context: Any) -> dict[str, Any]:
    """Task 1: Verify Gold DB freshness and backfill automatically if yesterday failed."""
    return ensure_latest_gold_data()


def _task_send_morning_briefing(**_context: Any) -> dict[str, Any]:
    """Task 2: Send 09:00 AM HOSE previous-session summary via Telegram Bot."""
    from alerting.run_morning_briefing import run_morning_briefing

    result = run_morning_briefing()
    if result.status == "partial_or_failed":
        raise RuntimeError(
            f"Gửi bản tin sáng HOSE thất bại cho phiên {result.trading_date}"
        )
    return {
        "status": result.status,
        "trading_date": result.trading_date,
        "messages_sent": result.messages_sent,
        "skipped_duplicate": result.skipped_duplicate,
    }


with DAG(
    dag_id="morning_hose_briefing",
    description="Gửi bản tin biến động HOSE phiên trước vào 09:00 sáng (T2-T6 giờ VN)",
    default_args=DEFAULT_ARGS,
    schedule="0 9 * * 1-5",
    start_date=pendulum.datetime(2026, 1, 1, tz=LOCAL_TZ),
    catchup=False,
    max_active_runs=1,
    tags=["hose", "alerting", "telegram", "morning-briefing"],
) as dag:
    ensure_latest_data = PythonOperator(
        task_id="ensure_latest_data",
        python_callable=_task_ensure_latest_data,
    )

    send_morning_briefing = PythonOperator(
        task_id="send_morning_briefing",
        python_callable=_task_send_morning_briefing,
    )

    ensure_latest_data >> send_morning_briefing
