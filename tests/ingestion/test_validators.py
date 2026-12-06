"""Unit tests for ingestion/validators.py."""

import logging
from datetime import datetime
from pathlib import Path

import polars as pl
import pytest

from ingestion.validators import validate_ohlcv

FIXTURE_PATH = (
    Path(__file__).resolve().parent.parent / "fixtures" / "sample_ohlcv.parquet"
)


def _sample_df() -> pl.DataFrame:
    """Build a small valid HOSE OHLCV DataFrame (prices in VND)."""
    return pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 1, 15, 0),
                datetime(2026, 10, 2, 15, 0),
                datetime(2026, 10, 3, 15, 0),
            ],
            "open": [95000.0, 96000.0, 97000.0],
            "high": [96500.0, 97500.0, 98500.0],
            "low": [94500.0, 95500.0, 96500.0],
            "close": [96000.0, 97000.0, 98000.0],
            "volume": [1_500_000, 1_800_000, 2_100_000],
            "symbol": ["FPT", "FPT", "FPT"],
        }
    )


def test_validate_ohlcv_accepts_valid_dataframe() -> None:
    """Valid OHLCV data passes without altering values."""
    df = _sample_df()
    result = validate_ohlcv(df)

    assert result.height == 3
    assert result.get_column("close").to_list() == [96000.0, 97000.0, 98000.0]


def test_validate_ohlcv_rejects_negative_price() -> None:
    """Validator rejects DataFrames containing any negative OHLC price."""
    df = _sample_df().with_columns(
        pl.when(pl.col("close") == 97000.0)
        .then(-100.0)
        .otherwise(pl.col("close"))
        .alias("close")
    )

    with pytest.raises(ValueError, match="giá âm"):
        validate_ohlcv(df)


def test_validate_ohlcv_rejects_negative_volume() -> None:
    """Validator rejects DataFrames with negative volume."""
    df = _sample_df().with_columns(pl.lit(-500).cast(pl.Int64).alias("volume"))

    with pytest.raises(ValueError, match="khối lượng âm"):
        validate_ohlcv(df)


def test_validate_ohlcv_fills_missing_close() -> None:
    """Missing close values are forward-filled from the previous session."""
    df = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 1, 15, 0),
                datetime(2026, 10, 2, 15, 0),
                datetime(2026, 10, 3, 15, 0),
            ],
            "open": [95000.0, 96000.0, 96500.0],
            "high": [96500.0, 97000.0, 98000.0],
            "low": [94500.0, 95500.0, 96000.0],
            "close": [96000.0, None, 97500.0],
            "volume": [1_500_000, 1_200_000, 1_900_000],
            "symbol": ["FPT", "FPT", "FPT"],
        }
    )

    result = validate_ohlcv(df)
    assert result.get_column("close").null_count() == 0
    assert result.get_column("close").to_list() == [96000.0, 96000.0, 97500.0]


def test_validate_ohlcv_drops_leading_null_close_and_rejects_all_null() -> None:
    """Leading null closes are dropped after forward-fill; all-null raises ValueError."""
    df_leading_null = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 1, 15, 0),
                datetime(2026, 10, 2, 15, 0),
            ],
            "open": [95000.0, 96000.0],
            "high": [96500.0, 97000.0],
            "low": [94500.0, 95500.0],
            "close": [None, 96500.0],
            "volume": [1_500_000, 1_200_000],
        }
    )
    cleaned = validate_ohlcv(df_leading_null)
    assert cleaned.height == 1
    assert cleaned.get_column("close").to_list() == [96500.0]

    df_all_null = df_leading_null.with_columns(
        pl.lit(None).cast(pl.Float64).alias("close")
    )
    with pytest.raises(ValueError, match="đều null"):
        validate_ohlcv(df_all_null)


def test_validate_ohlcv_rejects_empty_and_missing_columns() -> None:
    """Empty DataFrames or missing required columns raise ValueError."""
    empty_df = _sample_df().head(0)
    with pytest.raises(ValueError, match="rỗng"):
        validate_ohlcv(empty_df)

    missing_col_df = _sample_df().drop("volume")
    with pytest.raises(ValueError, match="Thiếu các cột"):
        validate_ohlcv(missing_col_df)


def test_validate_ohlcv_logs_outliers(caplog: pytest.LogCaptureFixture) -> None:
    """Outliers (high < low, close == 0, abnormal jump) are logged as warnings."""
    df = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 1, 15, 0),
                datetime(2026, 10, 2, 15, 0),
                datetime(2026, 10, 3, 15, 0),
            ],
            "open": [10000.0, 10000.0, 15000.0],
            "high": [9000.0, 10500.0, 16000.0],
            "low": [11000.0, 9500.0, 14500.0],
            "close": [10000.0, 0.0, 15000.0],
            "volume": [100_000, 200_000, 300_000],
        }
    )

    with caplog.at_level(logging.WARNING):
        result = validate_ohlcv(df, max_daily_return_pct=20.0)

    assert result.height == 3
    assert "high < low" in caplog.text
    assert "close = 0" in caplog.text
    assert "vượt 20.0%" in caplog.text


def test_validate_ohlcv_with_sample_fixture() -> None:
    """Fixture tests/fixtures/sample_ohlcv.parquet exists and passes validation."""
    assert FIXTURE_PATH.exists(), f"Missing fixture: {FIXTURE_PATH}"
    df = pl.read_parquet(FIXTURE_PATH)
    validated = validate_ohlcv(df)

    assert validated.height == 30
    assert validated.get_column("close").null_count() == 0
