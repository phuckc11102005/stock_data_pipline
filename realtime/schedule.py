"""HOSE trading session schedule utilities in Vietnam timezone (UTC+7)."""

from collections.abc import Sequence
from datetime import datetime, time, timedelta, timezone

ICT_TIMEZONE = timezone(timedelta(hours=7))

DEFAULT_HOSE_SESSIONS_ICT: tuple[tuple[str, str], ...] = (
    ("09:00", "11:30"),
    ("13:00", "14:45"),
)


def _to_ict(now: datetime | None) -> datetime:
    """Convert any datetime (or current clock) to Vietnam UTC+7."""
    if now is None:
        return datetime.now(ICT_TIMEZONE)
    if now.tzinfo is not None:
        return now.astimezone(ICT_TIMEZONE)
    return now.replace(tzinfo=ICT_TIMEZONE)


def _parse_hhmm(value: str) -> time:
    """Parse 'HH:MM' string into a datetime.time object."""
    hour_str, minute_str = value.strip().split(":")
    return time(int(hour_str), int(minute_str))


def is_hose_trading_hours(
    now: datetime | None = None,
    sessions: Sequence[tuple[str, str]] | None = None,
) -> bool:
    """Return True if the given Vietnam timestamp falls within HOSE trading hours."""
    ict_now = _to_ict(now)
    if ict_now.weekday() >= 5:
        return False

    current_time = ict_now.time().replace(tzinfo=None)
    windows = sessions if sessions is not None else DEFAULT_HOSE_SESSIONS_ICT
    for start_str, end_str in windows:
        if _parse_hhmm(start_str) <= current_time <= _parse_hhmm(end_str):
            return True
    return False


def get_hose_session_status(now: datetime | None = None) -> tuple[bool, str]:
    """Return (is_open, Vietnamese status label) for the HOSE exchange in ICT."""
    ict_now = _to_ict(now)
    if ict_now.weekday() >= 5:
        return False, "Thị trường HOSE đóng cửa (Cuối tuần)"

    t = ict_now.time().replace(tzinfo=None)
    if time(9, 0) <= t < time(9, 15):
        return True, "Đang giao dịch — Phiên ATO (09:00–09:15)"
    if time(9, 15) <= t <= time(11, 30):
        return True, "Đang giao dịch — Khớp lệnh liên tục sáng (09:15–11:30)"
    if time(11, 30) < t < time(13, 0):
        return False, "Nghỉ trưa HOSE (11:30–13:00)"
    if time(13, 0) <= t < time(14, 30):
        return True, "Đang giao dịch — Khớp lệnh liên tục chiều (13:00–14:30)"
    if time(14, 30) <= t <= time(14, 45):
        return True, "Đang giao dịch — Phiên ATC (14:30–14:45)"
    return False, "Thị trường HOSE đóng cửa"
