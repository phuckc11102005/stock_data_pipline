"""Unit tests for alerting/templates.py (signal templates & 09:00 AM HOSE briefing)."""

from datetime import date, datetime

from alerting.templates import (
    MAX_TELEGRAM_MESSAGE_LENGTH,
    SIGNAL_METADATA,
    format_morning_briefing,
    format_pct,
    format_price,
    format_signal_message,
    format_volume,
    split_telegram_message,
)


def test_all_signal_templates_concise_and_well_formatted() -> None:
    """All 9 signal types (7 classic TA + HOSE ceiling/floor) format under 200 chars."""
    assert len(SIGNAL_METADATA) == 9
    for sig_type, meta in SIGNAL_METADATA.items():
        msg = format_signal_message(
            symbol="FPT",
            signal_type=sig_type,
            close_price=96_500.0,
            pct_change=3.25,
            description="Tín hiệu kiểm thử ngắn gọn cho mã FPT",
            timestamp=datetime(2026, 10, 23, 15, 0),
        )
        assert meta["emoji"] in msg
        assert "FPT" in msg
        assert "96,500 VNĐ" in msg
        assert "+3.25%" in msg
        assert len(msg) < 200


def test_formatting_helpers() -> None:
    """Price, percentage, and volume formatters handle VND, index, and None cleanly."""
    assert format_price(96_500.0) == "96,500 VNĐ"
    assert format_price(1285.4, is_index=True) == "1,285.40"
    assert format_price(None) == "N/A"
    assert format_pct(2.5) == "+2.50%"
    assert format_pct(-1.75) == "-1.75%"
    assert format_pct(None) == "N/A"
    assert format_volume(12_500_000) == "12.50M"
    assert format_volume(850_000) == "850.0K"
    assert format_volume(500) == "500"
    assert format_volume(None) == "N/A"


def test_format_morning_briefing_includes_hose_sections_and_badges() -> None:
    """Morning briefing displays trading date, VNINDEX, top gainers/losers, ceiling/floor, signals."""
    index_rows = [
        {
            "symbol": "VNINDEX",
            "close": 1285.4,
            "pct_change": 0.85,
            "volume": 750_000_000,
        },
        {"symbol": "VN30", "close": 1340.2, "pct_change": 1.05, "volume": 320_000_000},
    ]
    equity_rows = [
        {"symbol": "FPT", "close": 135_000.0, "pct_change": 6.95},
        {"symbol": "VCB", "close": 92_000.0, "pct_change": 2.1},
        {"symbol": "HPG", "close": 27_500.0, "pct_change": 0.5},
        {"symbol": "SSI", "close": 25_000.0, "pct_change": -6.85},
    ]
    signal_rows = [
        {
            "symbol": "FPT",
            "signal_type": "HOSE_CEILING",
            "signal_strength": "HIGH",
            "description": "Tăng trần/cận trần HOSE: +6.95%",
        },
        {
            "symbol": "SSI",
            "signal_type": "HOSE_FLOOR",
            "signal_strength": "HIGH",
            "description": "Giảm sàn/cận sàn HOSE: -6.85%",
        },
    ]

    chunks = format_morning_briefing(
        trading_date=date(2026, 10, 23),
        index_rows=index_rows,
        equity_rows=equity_rows,
        signal_rows=signal_rows,
    )

    assert len(chunks) == 1
    body = chunks[0]
    assert "BẢN TIN SÁNG HOSE — Biến động phiên 23/10/2026" in body
    assert "VNINDEX" in body
    assert "1,285.40" in body
    assert "🔥TRẦN" in body
    assert "❄️SÀN" in body
    assert "FPT" in body
    assert "SSI" in body


def test_split_telegram_message_respects_max_length() -> None:
    """Messages exceeding 4096 characters are split cleanly along newlines."""
    long_text = "\n".join(f"Line {i:04d} - HOSE signal detail" for i in range(300))
    assert len(long_text) > MAX_TELEGRAM_MESSAGE_LENGTH

    chunks = split_telegram_message(long_text, max_length=1000)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)
    assert "\n".join(chunks) == long_text
