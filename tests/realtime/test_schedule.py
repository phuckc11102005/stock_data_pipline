"""Unit tests for realtime/schedule.py (HOSE trading windows in ICT)."""

from datetime import UTC, datetime

from realtime.schedule import get_hose_session_status, is_hose_trading_hours


def test_hose_trading_hours_weekday_windows() -> None:
    """HOSE trading hours are 09:00-11:30 and 13:00-14:45 Mon-Fri ICT."""
    # Friday 2026-10-23
    assert is_hose_trading_hours(datetime(2026, 10, 23, 8, 59)) is False
    assert is_hose_trading_hours(datetime(2026, 10, 23, 9, 0)) is True
    assert is_hose_trading_hours(datetime(2026, 10, 23, 10, 30)) is True
    assert is_hose_trading_hours(datetime(2026, 10, 23, 11, 31)) is False
    assert is_hose_trading_hours(datetime(2026, 10, 23, 12, 30)) is False
    assert is_hose_trading_hours(datetime(2026, 10, 23, 13, 0)) is True
    assert is_hose_trading_hours(datetime(2026, 10, 23, 14, 45)) is True
    assert is_hose_trading_hours(datetime(2026, 10, 23, 14, 46)) is False

    # UTC timestamp: 02:30 UTC == 09:30 ICT (open)
    assert is_hose_trading_hours(datetime(2026, 10, 23, 2, 30, tzinfo=UTC)) is True


def test_hose_session_status_labels_and_weekend() -> None:
    """Session status accurately classifies ATO, continuous, lunch, ATC, and weekend."""
    assert get_hose_session_status(datetime(2026, 10, 23, 9, 5))[0] is True
    assert "ATO" in get_hose_session_status(datetime(2026, 10, 23, 9, 5))[1]

    assert "sáng" in get_hose_session_status(datetime(2026, 10, 23, 10, 0))[1]
    assert get_hose_session_status(datetime(2026, 10, 23, 12, 0))[0] is False
    assert "Nghỉ trưa" in get_hose_session_status(datetime(2026, 10, 23, 12, 0))[1]

    assert "chiều" in get_hose_session_status(datetime(2026, 10, 23, 13, 30))[1]
    assert "ATC" in get_hose_session_status(datetime(2026, 10, 23, 14, 35))[1]

    # Saturday 2026-10-24
    is_open, label = get_hose_session_status(datetime(2026, 10, 24, 10, 0))
    assert is_open is False
    assert "Cuối tuần" in label
