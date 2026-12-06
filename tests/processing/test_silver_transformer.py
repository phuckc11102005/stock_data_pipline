"""Unit tests for processing/cleaners/silver_transformer.py."""

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from pytest_mock import MockerFixture

from processing.cleaners.silver_transformer import (
    ICT_TIMEZONE_NAME,
    SILVER_COLUMNS,
    build_silver_path,
    get_last_trading_date,
    save_silver_partitioned,
    transform_bronze_to_silver,
)

FIXTURE_PATH = (
    Path(__file__).resolve().parent.parent / "fixtures" / "sample_ohlcv.parquet"
)


def _raw_bronze_df() -> pl.DataFrame:
    """Create a small Bronze OHLCV DataFrame spanning two months."""
    return pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 9, 29, 15, 0),
                datetime(2026, 9, 30, 15, 0),
                datetime(2026, 10, 1, 15, 0),
            ],
            "open": [95000, 96000, 97000],
            "high": [96500, 97500, 98500],
            "low": [94500, 95500, 96500],
            "close": [96000.0, 97000.0, 98940.0],
            "volume": [1_500_000.0, 1_800_000.0, 2_000_000.0],
            "symbol": ["fpt", "fpt", "fpt"],
        }
    )


def test_forward_fill_missing_close() -> None:
    """Missing OHLC prices are forward-filled and missing volume becomes 0."""
    df = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 1, 15, 0),
                datetime(2026, 10, 2, 15, 0),
                datetime(2026, 10, 5, 15, 0),
            ],
            "open": [95000.0, None, 97000.0],
            "high": [96500.0, None, 98500.0],
            "low": [94500.0, None, 96500.0],
            "close": [96000.0, None, 98000.0],
            "volume": [1_500_000, None, 2_000_000],
            "symbol": ["FPT", "FPT", "FPT"],
        }
    )

    silver = transform_bronze_to_silver(df)
    assert silver.get_column("close").to_list() == [96000.0, 96000.0, 98000.0]
    assert silver.get_column("volume").to_list() == [1_500_000, 0, 2_000_000]


def test_timezone_converted_to_utc7() -> None:
    """Both UTC timezone-aware and naive timestamps convert cleanly to Asia/Ho_Chi_Minh."""
    df_utc = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 1, 8, 0, tzinfo=UTC),
                datetime(2026, 10, 2, 8, 0, tzinfo=UTC),
            ],
            "open": [95000.0, 96000.0],
            "high": [96000.0, 97000.0],
            "low": [94000.0, 95000.0],
            "close": [95500.0, 96500.0],
            "volume": [1_000_000, 1_100_000],
            "symbol": ["VCB", "VCB"],
        }
    )

    silver_utc = transform_bronze_to_silver(df_utc)
    ts_dtype = silver_utc.schema["timestamp"]
    assert isinstance(ts_dtype, pl.Datetime)
    assert ts_dtype.time_zone == ICT_TIMEZONE_NAME
    # 08:00 UTC == 15:00 Asia/Ho_Chi_Minh (HOSE close time)
    assert silver_utc.get_column("timestamp").dt.hour().to_list() == [15, 15]

    df_naive_utc = (
        _raw_bronze_df()
        .head(1)
        .with_columns(pl.lit(datetime(2026, 10, 1, 8, 0)).alias("timestamp"))
    )
    silver_from_naive_utc = transform_bronze_to_silver(df_naive_utc, assume_utc=True)
    assert silver_from_naive_utc.get_column("timestamp").dt.hour().to_list() == [15]


def test_duplicate_rows_removed() -> None:
    """Duplicate (symbol, timestamp) entries are deduplicated keeping the last row."""
    df = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 2, 15, 0),
                datetime(2026, 10, 1, 15, 0),
                datetime(2026, 10, 1, 15, 0),
            ],
            "open": [96000.0, 95000.0, 95100.0],
            "high": [97000.0, 96000.0, 96200.0],
            "low": [95500.0, 94500.0, 94800.0],
            "close": [96800.0, 95500.0, 95900.0],
            "volume": [1_500_000, 1_000_000, 1_250_000],
            "symbol": ["HPG", "HPG", "HPG"],
        }
    )

    silver = transform_bronze_to_silver(df)
    assert silver.height == 2
    assert silver.get_column("close").to_list() == [95900.0, 96800.0]


def test_volume_cast_to_int64() -> None:
    """Volume is cast to Int64, prices to Float64, and prev_close/pct_change computed."""
    silver = transform_bronze_to_silver(_raw_bronze_df())

    assert tuple(silver.columns) == SILVER_COLUMNS
    assert silver.schema["open"] == pl.Float64
    assert silver.schema["close"] == pl.Float64
    assert silver.schema["volume"] == pl.Int64
    assert silver.schema["symbol"] == pl.Utf8
    assert silver.get_column("symbol").to_list() == ["FPT", "FPT", "FPT"]

    assert silver.get_column("prev_close")[0] is None
    assert silver.get_column("pct_change")[0] is None
    assert silver.get_column("prev_close")[1] == 96000.0
    assert silver.get_column("pct_change")[2] == pytest.approx(2.0, abs=1e-4)


def test_last_trading_date_skips_weekend() -> None:
    """On Monday morning (or after a holiday), last trading date resolves to Friday."""
    df = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 22, 15, 0),  # Thursday
                datetime(2026, 10, 23, 15, 0),  # Friday
            ],
            "open": [95000.0, 96000.0],
            "high": [96000.0, 97000.0],
            "low": [94500.0, 95500.0],
            "close": [95800.0, 96500.0],
            "volume": [1_100_000, 1_300_000],
            "symbol": ["VCB", "VCB"],
        }
    )
    silver = transform_bronze_to_silver(df)

    # Monday 2026-10-26 09:00 AM ICT -> previous actual HOSE session is Friday 2026-10-23
    monday = date(2026, 10, 26)
    assert get_last_trading_date(silver, reference_date=monday) == date(2026, 10, 23)
    assert get_last_trading_date(silver) == date(2026, 10, 23)

    with pytest.raises(ValueError, match="Không tìm thấy phiên giao dịch"):
        get_last_trading_date(silver, reference_date=date(2026, 10, 20))


def test_save_silver_partitioned_uploads_monthly_paths(
    mocker: MockerFixture,
) -> None:
    """Silver data spanning Sep and Oct is written to separate YYYY/MM partitions."""
    silver = transform_bronze_to_silver(_raw_bronze_df())
    mock_storage = mocker.MagicMock()
    mock_storage.upload_parquet.side_effect = lambda df, bucket, path: (
        f"minio://{bucket}/{path}"
    )

    uris = save_silver_partitioned(silver, storage=mock_storage)

    assert uris == [
        "minio://silver/FPT/2026/09/data.parquet",
        "minio://silver/FPT/2026/10/data.parquet",
    ]
    assert mock_storage.upload_parquet.call_count == 2
    assert build_silver_path("vcb", 2026, 4) == "VCB/2026/04/data.parquet"


def test_silver_validation_errors_and_fixture() -> None:
    """Empty input or invalid partition inputs raise ValueError; fixture transforms cleanly."""
    with pytest.raises(ValueError, match="rỗng"):
        transform_bronze_to_silver(_raw_bronze_df().head(0))

    with pytest.raises(ValueError, match="Tháng"):
        build_silver_path("FPT", 2026, 13)

    with pytest.raises(ValueError, match="symbol"):
        build_silver_path("  ", 2026, 10)

    fixture_df = pl.read_parquet(FIXTURE_PATH)
    silver = transform_bronze_to_silver(fixture_df)
    assert silver.height == 30
    assert tuple(silver.columns) == SILVER_COLUMNS
    assert silver.get_column("pct_change").drop_nulls().len() == 29
