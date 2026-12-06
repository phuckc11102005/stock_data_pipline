"""Airflow failure notification callbacks (Telegram alerts on DAG/task failures)."""

import html
import logging
import os
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from alerting.telegram_bot import TelegramBotClient

logger = logging.getLogger(__name__)

ICT_TIMEZONE = timezone(timedelta(hours=7))
DEFAULT_AIRFLOW_UI_URL: str = "http://localhost:8080"


def _format_ict_time(raw_dt: Any) -> str:
    """Format logical/execution timestamp in Asia/Ho_Chi_Minh (UTC+7)."""
    if isinstance(raw_dt, datetime):
        if raw_dt.tzinfo is not None:
            return raw_dt.astimezone(ICT_TIMEZONE).strftime("%d/%m/%Y %H:%M:%S ICT")
        return raw_dt.strftime("%d/%m/%Y %H:%M:%S ICT")
    if raw_dt is None:
        return datetime.now(ICT_TIMEZONE).strftime("%d/%m/%Y %H:%M:%S ICT")
    return str(raw_dt)


def format_dag_failure_message(
    dag_id: str,
    task_id: str,
    logical_date: Any,
    exception: BaseException | str | None,
    log_url: str | None = None,
) -> str:
    """Build an HTML Telegram alert summarizing an Airflow task failure."""
    base_url = os.environ.get("AIRFLOW_UI_BASE_URL", DEFAULT_AIRFLOW_UI_URL).rstrip("/")
    resolved_url = log_url or f"{base_url}/dags/{dag_id}/grid"
    error_text = str(exception or "Unknown error").strip()
    if len(error_text) > 400:
        error_text = error_text[:397] + "..."

    return (
        "🚨 <b>[AIRFLOW DAG FAILED]</b>\n"
        f"• <b>DAG:</b> <code>{html.escape(dag_id)}</code>\n"
        f"• <b>Task:</b> <code>{html.escape(task_id)}</code>\n"
        f"• <b>Thời gian:</b> {html.escape(_format_ict_time(logical_date))}\n"
        f"• <b>Lỗi:</b> <code>{html.escape(error_text)}</code>\n"
        f"• <b>Log Airflow UI:</b> {html.escape(resolved_url)}"
    )


def notify_dag_failure(
    context: Mapping[str, Any],
    bot_client: TelegramBotClient | None = None,
) -> bool:
    """Airflow on_failure_callback that sends a Telegram alert with UI log link."""
    ti = context.get("task_instance") or context.get("ti")
    dag = context.get("dag")

    dag_id = str(
        getattr(dag, "dag_id", None)
        or getattr(ti, "dag_id", None)
        or context.get("dag_id", "unknown_dag")
    )
    task_id = str(
        getattr(ti, "task_id", None) or context.get("task_id", "unknown_task")
    )
    logical_date = context.get("logical_date") or context.get("execution_date")
    exception = context.get("exception")
    log_url = getattr(ti, "log_url", None) if ti is not None else context.get("log_url")

    message = format_dag_failure_message(
        dag_id=dag_id,
        task_id=task_id,
        logical_date=logical_date,
        exception=exception,
        log_url=log_url,
    )
    logger.error(
        "Airflow task thất bại | dag=%s | task=%s | error=%s",
        dag_id,
        task_id,
        exception,
    )

    client = bot_client or TelegramBotClient()
    return client.send_message(text=message, parse_mode="HTML", raise_on_failure=False)
