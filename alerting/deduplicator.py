"""Alert deduplicator backed by PostgreSQL 'alerts' table (24h / per-session guard)."""

import logging
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from config.settings import settings

logger = logging.getLogger(__name__)

_CHECK_SENT_SQL = text("""
    SELECT 1
    FROM alerts
    WHERE symbol = :symbol
      AND signal_type = :signal_type
      AND alert_date = :alert_date
      AND status = 'SENT'
    LIMIT 1
    """)

_INSERT_ALERT_SQL = text("""
    INSERT INTO alerts (
        symbol, signal_type, alert_date, channel, message, status, sent_at
    )
    VALUES (
        :symbol, :signal_type, :alert_date, :channel, :message, :status, CURRENT_TIMESTAMP
    )
    ON CONFLICT (symbol, signal_type, alert_date) DO NOTHING
    """)


def _normalize_date_str(alert_date: date | datetime | str) -> str:
    """Normalize alert date into ISO 'YYYY-MM-DD' format."""
    if isinstance(alert_date, datetime):
        return alert_date.date().isoformat()
    if isinstance(alert_date, date):
        return alert_date.isoformat()
    return date.fromisoformat(alert_date.strip()).isoformat()


class AlertDeduplicator:
    """Prevents sending duplicate alerts for the same (symbol, signal_type, date)."""

    def __init__(
        self,
        postgres_url: str | None = None,
        engine: Engine | None = None,
    ) -> None:
        """Initialize deduplicator with a SQLAlchemy Engine or connection URL."""
        self.postgres_url = postgres_url or settings.postgres_url
        self.engine: Engine = (
            engine
            if engine is not None
            else create_engine(self.postgres_url, pool_pre_ping=True)
        )

    def is_already_sent(
        self,
        symbol: str,
        signal_type: str,
        alert_date: date | datetime | str,
    ) -> bool:
        """Check whether an alert for (symbol, signal_type, alert_date) was already sent."""
        params = {
            "symbol": symbol.strip().upper(),
            "signal_type": signal_type.strip().upper(),
            "alert_date": _normalize_date_str(alert_date),
        }
        with self.engine.connect() as conn:
            row = conn.execute(_CHECK_SENT_SQL, params).fetchone()
        return row is not None

    def record_alert(
        self,
        symbol: str,
        signal_type: str,
        alert_date: date | datetime | str,
        message: str,
        channel: str = "telegram",
        status: str = "SENT",
    ) -> bool:
        """Record a sent alert in the alerts table. Returns True if newly inserted."""
        params = {
            "symbol": symbol.strip().upper(),
            "signal_type": signal_type.strip().upper(),
            "alert_date": _normalize_date_str(alert_date),
            "channel": channel,
            "message": message,
            "status": status,
        }
        with self.engine.begin() as conn:
            result = conn.execute(_INSERT_ALERT_SQL, params)
            inserted = (result.rowcount or 0) > 0
        if inserted:
            logger.info(
                "Đã lưu lịch sử cảnh báo | symbol=%s | signal=%s | date=%s",
                params["symbol"],
                params["signal_type"],
                params["alert_date"],
            )
        return inserted

    def filter_unsent_signals(
        self,
        signals: Sequence[Mapping[str, Any]],
        alert_date: date | datetime | str,
    ) -> list[dict[str, Any]]:
        """Filter out signals already sent for the given session date.

        Allows the same signal_type for different symbols while blocking duplicates
        of the same (symbol, signal_type) within the same trading session (24h).
        """
        date_str = _normalize_date_str(alert_date)
        unsent: list[dict[str, Any]] = []
        seen_in_batch: set[tuple[str, str]] = set()

        for sig in signals:
            sym = str(sig["symbol"]).strip().upper()
            sig_type = str(sig["signal_type"]).strip().upper()
            key = (sym, sig_type)
            if key in seen_in_batch:
                continue
            if self.is_already_sent(sym, sig_type, date_str):
                logger.debug(
                    "Bỏ qua tín hiệu trùng trong phiên | symbol=%s | signal=%s | date=%s",
                    sym,
                    sig_type,
                    date_str,
                )
                continue
            seen_in_batch.add(key)
            unsent.append(dict(sig))

        return unsent
