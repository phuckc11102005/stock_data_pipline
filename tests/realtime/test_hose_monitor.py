"""Unit tests for HOSEIntradayFetcher, IntradayCooldownGuard, and hose_monitor."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from alerting.telegram_bot import TelegramBotClient
from realtime.hose_monitor import (
    IntradayCooldownGuard,
    build_intraday_bronze_path,
    run_intraday_poll_cycle,
)
from realtime.intraday_fetcher import HOSEIntradayFetcher, normalize_intraday_ticks


def _create_realtime_db() -> Engine:
    """Create in-memory SQLite DB with stock_indicators and intraday_alerts."""
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("""
                CREATE TABLE stock_indicators (
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    close REAL NOT NULL
                )
                """))
        conn.execute(text("""
                CREATE TABLE intraday_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    detected_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    price REAL,
                    pct_change REAL,
                    volume INTEGER,
                    trade_value_vnd REAL,
                    severity TEXT NOT NULL,
                    message TEXT,
                    sent_to_telegram INTEGER NOT NULL DEFAULT 0
                )
                """))
        conn.execute(text("""
                INSERT INTO stock_indicators (timestamp, symbol, close)
                VALUES ('2026-10-22 15:00:00+0700', 'FPT', 100000.0)
                """))
    return engine


def test_intraday_fetcher_scales_thousand_vnd_and_retries(
    mocker: MockerFixture,
) -> None:
    """HOSEIntradayFetcher normalizes thousand-VND prices x1000 and retries on 429."""
    raw = pl.DataFrame(
        {
            "time": [datetime(2026, 10, 23, 9, 30, 0)],
            "price": [106.0],  # thousand VND -> 106,000 VND
            "volume": [12_000],
            "match_type": ["Buy"],
        }
    )
    fetcher = HOSEIntradayFetcher(max_retries=3, retry_base_seconds=0.0)
    mock_api = mocker.patch.object(
        fetcher,
        "_fetch_raw_intraday",
        side_effect=[RuntimeError("429 Too Many Requests"), raw],
    )

    df = fetcher.fetch_intraday("fpt")
    assert mock_api.call_count == 2
    assert df.get_column("price").to_list() == [106_000.0]
    assert df.get_column("symbol").to_list() == ["FPT"]
    assert normalize_intraday_ticks(None, "FPT").is_empty()


def test_cooldown_guard_blocks_within_window_and_allows_after() -> None:
    """Cooldown blocks repeat (symbol, alert_type) for 15 minutes but allows others."""
    guard = IntradayCooldownGuard(cooldown_minutes=15)
    t0 = datetime(2026, 10, 23, 9, 30, 0)

    assert guard.is_in_cooldown("FPT", "WHALE_TRADE", t0) is False
    guard.mark_sent("FPT", "WHALE_TRADE", t0)

    assert (
        guard.is_in_cooldown("FPT", "WHALE_TRADE", t0 + timedelta(minutes=10)) is True
    )
    assert (
        guard.is_in_cooldown("VCB", "WHALE_TRADE", t0 + timedelta(minutes=10)) is False
    )
    assert (
        guard.is_in_cooldown("FPT", "WHALE_TRADE", t0 + timedelta(minutes=16)) is False
    )


def test_run_intraday_poll_cycle_end_to_end_with_cooldown(
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    """Poll cycle uploads Bronze snapshot, sends Telegram alert, writes DB, and honors cooldown."""
    symbols_yaml = tmp_path / "symbols.yaml"
    symbols_yaml.write_text(
        """
market:
  exchange: HOSE
watchlist:
  - symbol: FPT
    name: FPT Corp
realtime_hose:
  cooldown_minutes: 15
""".strip(),
        encoding="utf-8",
    )

    whale_ticks = pl.DataFrame(
        {
            "timestamp": [datetime(2026, 10, 23, 9, 31, 0)],
            "price": [106_000.0],
            "volume": [15_000],  # 1.59B VND + 6.0% near ceiling
            "match_type": ["Buy"],
            "symbol": ["FPT"],
        }
    )

    mock_fetcher = mocker.MagicMock(spec=HOSEIntradayFetcher)
    mock_fetcher.fetch_intraday.return_value = whale_ticks
    mock_storage = mocker.MagicMock()
    engine = _create_realtime_db()

    sent_msgs: list[dict[str, Any]] = []

    def _mock_tg(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        sent_msgs.append(payload)
        return 200, '{"ok": true}'

    bot = TelegramBotClient(
        bot_token="tok",
        default_chat_id="-1001",
        retry_base_seconds=0.0,
        transport=_mock_tg,
    )
    guard = IntradayCooldownGuard(cooldown_minutes=15)
    t0 = datetime(2026, 10, 23, 9, 31, 0)

    # First sweep: emits WHALE_TRADE + NEAR_CEILING_FLOOR
    emitted_1 = run_intraday_poll_cycle(
        fetcher=mock_fetcher,
        storage=mock_storage,
        engine=engine,
        bot_client=bot,
        cooldown=guard,
        symbols_path=symbols_yaml,
        request_delay=0.0,
        now=t0,
    )
    assert len(emitted_1) == 2
    assert len(sent_msgs) == 2
    mock_storage.upload_parquet.assert_called_once()
    assert (
        build_intraday_bronze_path("fpt", t0) == "intraday/FPT/2026-10-23/0931.parquet"
    )

    with engine.connect() as conn:
        db_count = conn.execute(text("SELECT COUNT(*) FROM intraday_alerts")).scalar()
    assert db_count == 2

    # Second sweep 5 minutes later: blocked by 15-minute cooldown
    emitted_2 = run_intraday_poll_cycle(
        fetcher=mock_fetcher,
        storage=mock_storage,
        engine=engine,
        bot_client=bot,
        cooldown=guard,
        symbols_path=symbols_yaml,
        request_delay=0.0,
        now=t0 + timedelta(minutes=5),
    )
    assert emitted_2 == []
    assert len(sent_msgs) == 2
