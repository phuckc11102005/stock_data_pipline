"""Unit tests for ingestion/fetchers/vnstock_fetcher.py."""

from datetime import datetime

import polars as pl
import pytest
from pytest_mock import MockerFixture

from ingestion.fetchers.base import (
    OHLCV_COLUMNS,
    RateLimitError,
    SymbolNotFoundError,
)
from ingestion.fetchers.vnstock_fetcher import VNStockFetcher


def _mock_raw_vnstock_df(scale_thousand: bool = True) -> pl.DataFrame:
    """Create raw vnstock-like OHLCV DataFrame (with 'time' column)."""
    factor = 1.0 if scale_thousand else 1000.0
    return pl.DataFrame(
        {
            "time": [datetime(2026, 10, 1), datetime(2026, 10, 2)],
            "open": [95.0 * factor, 96.0 * factor],
            "high": [96.5 * factor, 97.5 * factor],
            "low": [94.5 * factor, 95.5 * factor],
            "close": [96.0 * factor, 97.0 * factor],
            "volume": [1_500_000, 1_800_000],
        }
    )


def test_vnstock_fetch_returns_schema_and_scales_thousand_vnd(
    mocker: MockerFixture,
) -> None:
    """HOSE equity prices in thousand-VND (< 1000) are scaled x1000 to VND."""
    fetcher = VNStockFetcher(retry_base_seconds=0.0)
    mocker.patch.object(
        fetcher,
        "_fetch_raw_dataframe",
        return_value=_mock_raw_vnstock_df(scale_thousand=True),
    )

    df = fetcher.fetch_ohlcv("fpt", "2026-10-01", "2026-10-02")

    assert tuple(df.columns) == OHLCV_COLUMNS
    assert df.get_column("symbol").to_list() == ["FPT", "FPT"]
    assert df.get_column("close").to_list() == [96000.0, 97000.0]
    assert df.schema["volume"] == pl.Int64


def test_vnstock_fetch_preserves_full_vnd_prices(mocker: MockerFixture) -> None:
    """HOSE equity prices already in full VND (>= 1000) are not multiplied again."""
    fetcher = VNStockFetcher(retry_base_seconds=0.0)
    mocker.patch.object(
        fetcher,
        "_fetch_raw_dataframe",
        return_value=_mock_raw_vnstock_df(scale_thousand=False),
    )

    df = fetcher.fetch_ohlcv("VCB", "2026-10-01", "2026-10-02")
    assert df.get_column("close").to_list() == [96000.0, 97000.0]


def test_vnstock_fetch_does_not_scale_market_indices(mocker: MockerFixture) -> None:
    """Market indices like VNINDEX/VN30 remain in index points without x1000."""
    fetcher = VNStockFetcher(retry_base_seconds=0.0)
    raw_index = pl.DataFrame(
        {
            "time": [datetime(2026, 10, 1), datetime(2026, 10, 2)],
            "open": [950.0, 955.0],
            "high": [960.0, 965.0],
            "low": [945.0, 950.0],
            "close": [955.0, 962.0],
            "volume": [700_000_000, 810_000_000],
        }
    )
    mocker.patch.object(fetcher, "_fetch_raw_dataframe", return_value=raw_index)

    df = fetcher.fetch_ohlcv("VNINDEX", "2026-10-01", "2026-10-02")
    assert df.get_column("close").to_list() == [955.0, 962.0]


def test_vnstock_fetch_retries_on_rate_limit(mocker: MockerFixture) -> None:
    """Transient HTTP 429 rate limits are retried up to 3 attempts."""
    fetcher = VNStockFetcher(max_retries=3, retry_base_seconds=0.0)
    mock_api = mocker.patch.object(
        fetcher,
        "_fetch_raw_dataframe",
        side_effect=[
            RuntimeError("429 Too Many Requests"),
            RateLimitError("Rate limit exceeded"),
            _mock_raw_vnstock_df(scale_thousand=True),
        ],
    )

    df = fetcher.fetch_ohlcv("HPG", "2026-10-01", "2026-10-02")
    assert mock_api.call_count == 3
    assert df.height == 2


def test_vnstock_fetch_raises_after_max_retries(mocker: MockerFixture) -> None:
    """RateLimitError is re-raised after exhausting all 3 attempts."""
    fetcher = VNStockFetcher(max_retries=3, retry_base_seconds=0.0)
    mock_api = mocker.patch.object(
        fetcher,
        "_fetch_raw_dataframe",
        side_effect=RuntimeError("rate limit reached"),
    )

    with pytest.raises(RateLimitError):
        fetcher.fetch_ohlcv("SSI", "2026-10-01", "2026-10-02")

    assert mock_api.call_count == 3


def test_vnstock_fetch_does_not_retry_symbol_not_found(mocker: MockerFixture) -> None:
    """Non-recoverable SymbolNotFoundError fails immediately without retry."""
    fetcher = VNStockFetcher(max_retries=3, retry_base_seconds=0.0)
    mock_api = mocker.patch.object(
        fetcher,
        "_fetch_raw_dataframe",
        return_value=pl.DataFrame(),
    )

    with pytest.raises(SymbolNotFoundError):
        fetcher.fetch_ohlcv("INVALID_TICKER", "2026-10-01", "2026-10-02")

    assert mock_api.call_count == 1
