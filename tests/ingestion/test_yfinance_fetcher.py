"""Unit tests for ingestion/fetchers/yfinance_fetcher.py."""

from datetime import datetime

import polars as pl
import pytest
from pytest_mock import MockerFixture

from ingestion.fetchers.base import (
    OHLCV_COLUMNS,
    RateLimitError,
    SymbolNotFoundError,
)
from ingestion.fetchers.yfinance_fetcher import YFinanceFetcher


def _mock_raw_yfinance_df() -> pl.DataFrame:
    """Build a raw yfinance-style DataFrame (capitalized columns)."""
    return pl.DataFrame(
        {
            "Date": [datetime(2026, 10, 1), datetime(2026, 10, 2)],
            "Open": [220.0, 222.0],
            "High": [225.0, 226.5],
            "Low": [218.5, 221.0],
            "Close": [224.0, 225.5],
            "Volume": [45_000_000, 50_000_000],
        }
    )


def test_fetch_retries_on_rate_limit(mocker: MockerFixture) -> None:
    """YFinanceFetcher retries 3 times on rate-limit errors before raising."""
    fetcher = YFinanceFetcher(max_retries=3, retry_base_seconds=0.0)
    mock_api = mocker.patch.object(
        fetcher,
        "_fetch_raw_dataframe",
        side_effect=[
            RuntimeError("429 Too Many Requests"),
            RateLimitError("Rate limit hit"),
            _mock_raw_yfinance_df(),
        ],
    )

    result = fetcher.fetch_ohlcv("AAPL", "2026-10-01", "2026-10-02")
    assert mock_api.call_count == 3
    assert result.height == 2


def test_fetch_returns_correct_schema(mocker: MockerFixture) -> None:
    """YFinanceFetcher returns standardized OHLCV columns and Polars dtypes."""
    fetcher = YFinanceFetcher(retry_base_seconds=0.0)
    mocker.patch.object(
        fetcher,
        "_fetch_raw_dataframe",
        return_value=_mock_raw_yfinance_df(),
    )

    result = fetcher.fetch_ohlcv("aapl", "2026-10-01", "2026-10-02")

    assert tuple(result.columns) == OHLCV_COLUMNS
    assert result.schema["open"] == pl.Float64
    assert result.schema["high"] == pl.Float64
    assert result.schema["low"] == pl.Float64
    assert result.schema["close"] == pl.Float64
    assert result.schema["volume"] == pl.Int64
    assert result.schema["symbol"] == pl.Utf8
    assert result.get_column("symbol").to_list() == ["AAPL", "AAPL"]


def test_fetch_does_not_retry_symbol_not_found(mocker: MockerFixture) -> None:
    """Empty result raises SymbolNotFoundError on the first attempt without retry."""
    fetcher = YFinanceFetcher(max_retries=3, retry_base_seconds=0.0)
    mock_api = mocker.patch.object(
        fetcher,
        "_fetch_raw_dataframe",
        return_value=pl.DataFrame(),
    )

    with pytest.raises(SymbolNotFoundError):
        fetcher.fetch_ohlcv("NO_SUCH_STOCK", "2026-10-01", "2026-10-02")

    assert mock_api.call_count == 1
