"""Unit tests for PostgresGoldWriter upsert and run_gold orchestration."""

from datetime import datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from processing.cleaners.silver_transformer import transform_bronze_to_silver
from processing.run_gold import compute_all_indicators, run_gold
from processing.signals.detector import detect_signals
from processing.storage.postgres_writer import PostgresGoldWriter


def _create_in_memory_gold_engine() -> Engine:
    """Create an in-memory SQLite engine mirroring PostgreSQL Gold tables."""
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("""
                CREATE TABLE stock_indicators (
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    open REAL,
                    high REAL,
                    low REAL,
                    close REAL NOT NULL,
                    prev_close REAL,
                    pct_change REAL,
                    volume INTEGER,
                    sma20 REAL,
                    sma50 REAL,
                    sma200 REAL,
                    ema12 REAL,
                    ema26 REAL,
                    rsi14 REAL,
                    macd REAL,
                    macd_signal REAL,
                    macd_hist REAL,
                    bb_upper REAL,
                    bb_middle REAL,
                    bb_lower REAL,
                    vol_sma20 REAL,
                    volume_ratio REAL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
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
                    close_price REAL,
                    pct_change REAL,
                    description TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (symbol, timestamp, signal_type)
                )
                """))
    return engine


def _build_silver_sample(symbol: str = "FPT", rows: int = 35) -> pl.DataFrame:
    """Build a multi-session Silver DataFrame suitable for Gold indicator computation."""
    start = datetime(2026, 9, 1, 15, 0)
    data = []
    price = 90_000.0
    for i in range(rows):
        close = price + (1_500.0 if i == rows - 1 else 300.0)
        vol = 5_000_000 if i == rows - 1 else 1_200_000
        data.append(
            {
                "timestamp": start + timedelta(days=i),
                "open": price,
                "high": close + 400.0,
                "low": price - 300.0,
                "close": close,
                "volume": vol,
                "symbol": symbol,
            }
        )
        price = close
    return transform_bronze_to_silver(pl.DataFrame(data))


def test_postgres_gold_writer_upsert_is_idempotent() -> None:
    """Running upsert twice updates existing rows without creating duplicates."""
    engine = _create_in_memory_gold_engine()
    writer = PostgresGoldWriter(engine=engine)

    silver_df = _build_silver_sample("FPT", rows=35)
    indicators_df = compute_all_indicators(silver_df)
    signals_df = detect_signals(indicators_df)

    first_ind = writer.upsert_indicators(indicators_df)
    second_ind = writer.upsert_indicators(indicators_df)
    assert first_ind == 35
    assert second_ind == 35

    first_sig = writer.upsert_signals(signals_df)
    second_sig = writer.upsert_signals(signals_df)
    assert first_sig == second_sig
    assert first_sig >= 1

    with engine.connect() as conn:
        ind_total = conn.execute(text("SELECT COUNT(*) FROM stock_indicators")).scalar()
        sig_total = conn.execute(text("SELECT COUNT(*) FROM stock_signals")).scalar()

    assert ind_total == 35
    assert sig_total == first_sig


def test_postgres_gold_writer_validates_missing_columns() -> None:
    """Empty DataFrames return 0; missing columns raise ValueError."""
    engine = _create_in_memory_gold_engine()
    writer = PostgresGoldWriter(engine=engine)

    assert writer.upsert_indicators(pl.DataFrame()) == 0
    assert writer.upsert_signals(pl.DataFrame()) == 0

    with pytest.raises(ValueError, match="stock_indicators"):
        writer.upsert_indicators(pl.DataFrame({"symbol": ["FPT"]}))
    with pytest.raises(ValueError, match="stock_signals"):
        writer.upsert_signals(pl.DataFrame({"symbol": ["FPT"]}))


def test_run_gold_end_to_end_with_mocked_minio_and_sqlite(
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    """run_gold reads Silver partitions, computes indicators/signals, and upserts DB."""
    symbols_yaml = tmp_path / "symbols.yaml"
    symbols_yaml.write_text(
        """
market:
  exchange: HOSE
  price_limit_pct: 7.0
indices:
  - symbol: VNINDEX
    name: VN-Index
watchlist:
  - symbol: FPT
    name: FPT Corp
""".strip(),
        encoding="utf-8",
    )

    silver_fpt = _build_silver_sample("FPT", rows=35)
    mock_storage = mocker.MagicMock()

    def _list_objects(bucket: str, prefix: str = "") -> list[str]:
        if prefix == "FPT/":
            return ["FPT/2026/09/data.parquet", "FPT/2026/10/data.parquet"]
        return []

    mock_storage.list_objects.side_effect = _list_objects
    mock_storage.download_parquet.side_effect = [
        silver_fpt.head(20),
        silver_fpt.tail(15),
    ]

    engine = _create_in_memory_gold_engine()
    writer = PostgresGoldWriter(engine=engine)

    results = run_gold(
        symbols_path=symbols_yaml,
        storage=mock_storage,
        writer=writer,
    )
    by_symbol = {r.symbol: r for r in results}

    assert by_symbol["FPT"].status == "success"
    assert by_symbol["FPT"].indicator_rows == 35
    assert by_symbol["FPT"].signal_rows >= 1
    assert by_symbol["VNINDEX"].status == "failed"
