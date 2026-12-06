"""Unit tests for alerting/deduplicator.py (24h / per-session anti-spam)."""

from datetime import date

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from alerting.deduplicator import AlertDeduplicator


def _create_alerts_engine() -> Engine:
    """Create an in-memory SQLite engine with the 'alerts' schema."""
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("""
                CREATE TABLE alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    alert_date TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT 'telegram',
                    message TEXT,
                    status TEXT NOT NULL DEFAULT 'SENT',
                    sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (symbol, signal_type, alert_date)
                )
                """))
    return engine


def test_same_signal_not_sent_twice_in_24h() -> None:
    """Same (symbol, signal_type) is blocked on a second attempt in the same session."""
    dedup = AlertDeduplicator(engine=_create_alerts_engine())
    session_date = date(2026, 10, 23)

    assert dedup.is_already_sent("FPT", "GOLDEN_CROSS", session_date) is False
    assert (
        dedup.record_alert("FPT", "GOLDEN_CROSS", session_date, "First alert") is True
    )
    assert dedup.is_already_sent("FPT", "GOLDEN_CROSS", session_date) is True
    # Second insert for same session is ignored by UNIQUE constraint
    assert dedup.record_alert("FPT", "GOLDEN_CROSS", session_date, "Duplicate") is False

    unsent = dedup.filter_unsent_signals(
        [{"symbol": "FPT", "signal_type": "GOLDEN_CROSS"}],
        session_date,
    )
    assert unsent == []


def test_different_symbols_both_alerted() -> None:
    """Same signal_type on different HOSE tickers are both allowed in the same session."""
    dedup = AlertDeduplicator(engine=_create_alerts_engine())
    session_date = date(2026, 10, 23)

    dedup.record_alert("FPT", "VOLUME_SPIKE", session_date, "FPT volume spike")

    unsent = dedup.filter_unsent_signals(
        [
            {"symbol": "FPT", "signal_type": "VOLUME_SPIKE"},
            {"symbol": "VCB", "signal_type": "VOLUME_SPIKE"},
            {"symbol": "HPG", "signal_type": "VOLUME_SPIKE"},
        ],
        session_date,
    )
    assert [item["symbol"] for item in unsent] == ["VCB", "HPG"]


def test_same_signal_allowed_on_next_trading_day() -> None:
    """A signal sent yesterday is allowed again on a new trading date."""
    dedup = AlertDeduplicator(engine=_create_alerts_engine())
    dedup.record_alert("FPT", "RSI_OVERBOUGHT", date(2026, 10, 22), "Day 1")

    assert dedup.is_already_sent("FPT", "RSI_OVERBOUGHT", date(2026, 10, 22)) is True
    assert dedup.is_already_sent("FPT", "RSI_OVERBOUGHT", date(2026, 10, 23)) is False
