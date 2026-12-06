"""End-to-end alerting flow test (DB -> Morning Briefing -> Mock Telegram -> 24h Dedup)."""

from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from alerting.deduplicator import AlertDeduplicator
from alerting.run_morning_briefing import run_morning_briefing
from alerting.telegram_bot import TelegramBotClient


def _setup_full_gold_and_alerts_db() -> Engine:
    """Create in-memory SQLite DB containing stock_indicators, stock_signals, and alerts."""
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("""
                CREATE TABLE stock_indicators (
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    open REAL, high REAL, low REAL, close REAL NOT NULL,
                    prev_close REAL, pct_change REAL, volume INTEGER,
                    UNIQUE (symbol, timestamp)
                )
                """))
        conn.execute(text("""
                CREATE TABLE stock_signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    signal_strength TEXT NOT NULL,
                    close_price REAL, pct_change REAL, description TEXT,
                    UNIQUE (symbol, timestamp, signal_type)
                )
                """))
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
        # Seed Friday HOSE session (2026-10-23) to be briefed on Monday 09:00 AM
        conn.execute(text("""
                INSERT INTO stock_indicators
                    (timestamp, symbol, open, high, low, close, prev_close, pct_change, volume)
                VALUES
                    ('2026-10-23 15:00:00+0700', 'VNINDEX', 1275.0, 1288.0, 1272.0, 1285.4, 1274.5, 0.85, 780000000),
                    ('2026-10-23 15:00:00+0700', 'FPT', 126500.0, 135000.0, 126500.0, 135000.0, 126250.0, 6.93, 4500000),
                    ('2026-10-23 15:00:00+0700', 'SSI', 26800.0, 26900.0, 25000.0, 25000.0, 26850.0, -6.89, 18000000)
                """))
        conn.execute(text("""
                INSERT INTO stock_signals
                    (timestamp, symbol, signal_type, signal_strength, close_price, pct_change, description)
                VALUES
                    ('2026-10-23 15:00:00+0700', 'FPT', 'HOSE_CEILING', 'HIGH', 135000.0, 6.93, 'Tăng trần/cận trần HOSE: +6.93%'),
                    ('2026-10-23 15:00:00+0700', 'SSI', 'VOLUME_SPIKE', 'HIGH', 25000.0, -6.89, 'Đột biến khối lượng: gấp 2.8x')
                """))
    return engine


def test_morning_briefing_flow_sends_once_and_deduplicates_second_run(
    tmp_path: Path,
) -> None:
    """Full alerting flow: sends formatted HOSE briefing on run 1 and skips duplicate run 2."""
    engine = _setup_full_gold_and_alerts_db()
    sent_payloads: list[dict[str, Any]] = []

    def _mock_telegram(
        url: str, payload: dict[str, Any], timeout: float
    ) -> tuple[int, str]:
        sent_payloads.append(payload)
        return 200, '{"ok": true}'

    bot = TelegramBotClient(
        bot_token="mock_token",
        default_chat_id="-100999",
        retry_base_seconds=0.0,
        transport=_mock_telegram,
    )
    dedup = AlertDeduplicator(engine=engine)

    # First run: sends 1 Morning Briefing + 2 individual signals
    first = run_morning_briefing(
        engine=engine,
        bot_client=bot,
        deduplicator=dedup,
        send_individual_signals=True,
    )
    assert first.status == "sent"
    assert first.trading_date == "2026-10-23"
    assert first.messages_sent == 3
    assert first.skipped_duplicate is False
    assert "BẢN TIN SÁNG HOSE — Biến động phiên 23/10/2026" in sent_payloads[0]["text"]
    assert "VNINDEX" in sent_payloads[0]["text"]
    assert "🔥TRẦN" in sent_payloads[0]["text"]

    # Second run for the same session: blocked completely by deduplicator
    second = run_morning_briefing(
        engine=engine,
        bot_client=bot,
        deduplicator=dedup,
        send_individual_signals=True,
    )
    assert second.status == "skipped"
    assert second.skipped_duplicate is True
    assert second.messages_sent == 0
    assert len(sent_payloads) == 3

    # Dry-run prints preview without sending or mutating alerts
    dry = run_morning_briefing(
        engine=engine, bot_client=bot, deduplicator=dedup, dry_run=True
    )
    assert dry.status == "dry_run"
    assert len(dry.preview_messages) == 1
    assert len(sent_payloads) == 3
