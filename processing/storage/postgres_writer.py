"""PostgreSQL Gold Layer writer with idempotent upsert for indicators and signals."""

import logging
import math
from typing import Any

import polars as pl
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from config.settings import settings

logger = logging.getLogger(__name__)

INDICATOR_DB_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "symbol",
    "open",
    "high",
    "low",
    "close",
    "prev_close",
    "pct_change",
    "volume",
    "sma20",
    "sma50",
    "sma200",
    "ema12",
    "ema26",
    "rsi14",
    "macd",
    "macd_signal",
    "macd_hist",
    "bb_upper",
    "bb_middle",
    "bb_lower",
    "vol_sma20",
    "volume_ratio",
)

SIGNAL_DB_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "symbol",
    "signal_type",
    "signal_strength",
    "close_price",
    "pct_change",
    "description",
)

_UPSERT_INDICATORS_SQL = text("""
    INSERT INTO stock_indicators (
        timestamp, symbol, open, high, low, close, prev_close, pct_change, volume,
        sma20, sma50, sma200, ema12, ema26, rsi14,
        macd, macd_signal, macd_hist,
        bb_upper, bb_middle, bb_lower,
        vol_sma20, volume_ratio, updated_at
    )
    VALUES (
        :timestamp, :symbol, :open, :high, :low, :close, :prev_close, :pct_change, :volume,
        :sma20, :sma50, :sma200, :ema12, :ema26, :rsi14,
        :macd, :macd_signal, :macd_hist,
        :bb_upper, :bb_middle, :bb_lower,
        :vol_sma20, :volume_ratio, CURRENT_TIMESTAMP
    )
    ON CONFLICT (symbol, timestamp) DO UPDATE SET
        open = EXCLUDED.open,
        high = EXCLUDED.high,
        low = EXCLUDED.low,
        close = EXCLUDED.close,
        prev_close = EXCLUDED.prev_close,
        pct_change = EXCLUDED.pct_change,
        volume = EXCLUDED.volume,
        sma20 = EXCLUDED.sma20,
        sma50 = EXCLUDED.sma50,
        sma200 = EXCLUDED.sma200,
        ema12 = EXCLUDED.ema12,
        ema26 = EXCLUDED.ema26,
        rsi14 = EXCLUDED.rsi14,
        macd = EXCLUDED.macd,
        macd_signal = EXCLUDED.macd_signal,
        macd_hist = EXCLUDED.macd_hist,
        bb_upper = EXCLUDED.bb_upper,
        bb_middle = EXCLUDED.bb_middle,
        bb_lower = EXCLUDED.bb_lower,
        vol_sma20 = EXCLUDED.vol_sma20,
        volume_ratio = EXCLUDED.volume_ratio,
        updated_at = CURRENT_TIMESTAMP
    """)

_UPSERT_SIGNALS_SQL = text("""
    INSERT INTO stock_signals (
        timestamp, symbol, signal_type, signal_strength,
        close_price, pct_change, description
    )
    VALUES (
        :timestamp, :symbol, :signal_type, :signal_strength,
        :close_price, :pct_change, :description
    )
    ON CONFLICT (symbol, timestamp, signal_type) DO UPDATE SET
        signal_strength = EXCLUDED.signal_strength,
        close_price = EXCLUDED.close_price,
        pct_change = EXCLUDED.pct_change,
        description = EXCLUDED.description
    """)


class GoldStorageError(Exception):
    """Raised when writing Gold indicators or signals to PostgreSQL fails."""


def _sanitize_value(value: Any) -> Any:
    """Convert float NaN/Inf to None so PostgreSQL receives clean SQL NULL."""
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return value


def _to_db_records(
    df: pl.DataFrame,
    columns: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Prepare sanitized row dictionaries for SQLAlchemy executemany upsert."""
    ts_dtype = df.schema.get("timestamp")
    prepared = df
    # Avoid Python zoneinfo dependency on Windows when materializing tz-aware timestamps
    if isinstance(ts_dtype, pl.Datetime) and ts_dtype.time_zone is not None:
        prepared = prepared.with_columns(
            pl.col("timestamp").dt.strftime("%Y-%m-%d %H:%M:%S%z").alias("timestamp")
        )

    selected = prepared.select(list(columns))
    records: list[dict[str, Any]] = []
    for row in selected.iter_rows(named=True):
        records.append({k: _sanitize_value(v) for k, v in row.items()})
    return records


class PostgresGoldWriter:
    """Upsert writer for Gold Layer tables (stock_indicators and stock_signals)."""

    def __init__(
        self,
        postgres_url: str | None = None,
        engine: Engine | None = None,
    ) -> None:
        """Initialize writer with an explicit SQLAlchemy Engine or connection URL."""
        self.postgres_url = postgres_url or settings.postgres_url
        self.engine: Engine = (
            engine
            if engine is not None
            else create_engine(self.postgres_url, pool_pre_ping=True)
        )

    def upsert_indicators(self, df: pl.DataFrame) -> int:
        """Upsert indicator rows into stock_indicators (keyed by symbol, timestamp).

        Args:
            df: Polars DataFrame containing all INDICATOR_DB_COLUMNS.

        Returns:
            Number of rows upserted.
        """
        if df.is_empty():
            return 0

        missing = [col for col in INDICATOR_DB_COLUMNS if col not in df.columns]
        if missing:
            raise ValueError(f"Thiếu cột khi ghi stock_indicators: {missing}")

        records = _to_db_records(df, INDICATOR_DB_COLUMNS)
        try:
            with self.engine.begin() as conn:
                conn.execute(_UPSERT_INDICATORS_SQL, records)
        except SQLAlchemyError as exc:
            logger.error("Lỗi upsert stock_indicators: %s", exc)
            raise GoldStorageError(f"Không thể upsert stock_indicators: {exc}") from exc

        logger.info("Đã upsert %d dòng vào bảng stock_indicators.", len(records))
        return len(records)

    def upsert_signals(self, df: pl.DataFrame) -> int:
        """Upsert signal rows into stock_signals (keyed by symbol, timestamp, signal_type).

        Args:
            df: Polars DataFrame containing all SIGNAL_DB_COLUMNS.

        Returns:
            Number of signal rows upserted.
        """
        if df.is_empty():
            return 0

        missing = [col for col in SIGNAL_DB_COLUMNS if col not in df.columns]
        if missing:
            raise ValueError(f"Thiếu cột khi ghi stock_signals: {missing}")

        records = _to_db_records(df, SIGNAL_DB_COLUMNS)
        try:
            with self.engine.begin() as conn:
                conn.execute(_UPSERT_SIGNALS_SQL, records)
        except SQLAlchemyError as exc:
            logger.error("Lỗi upsert stock_signals: %s", exc)
            raise GoldStorageError(f"Không thể upsert stock_signals: {exc}") from exc

        logger.info("Đã upsert %d tín hiệu vào bảng stock_signals.", len(records))
        return len(records)
