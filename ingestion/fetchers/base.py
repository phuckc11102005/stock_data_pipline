"""Abstract base fetcher, shared exceptions, and OHLCV schema helpers."""

from abc import ABC, abstractmethod
from typing import Any

import polars as pl

OHLCV_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "symbol",
)

DEFAULT_RETRY_ATTEMPTS: int = 3
INDEX_SYMBOLS: frozenset[str] = frozenset({"VNINDEX", "VN30", "HNXINDEX", "UPCOMINDEX"})

_TIMESTAMP_ALIASES: tuple[str, ...] = ("timestamp", "time", "date", "datetime")


class DataFetchError(Exception):
    """Base exception raised when fetching market data fails."""


class RateLimitError(DataFetchError):
    """Raised when an upstream market data API throttles requests."""


class SymbolNotFoundError(DataFetchError):
    """Raised when a requested ticker symbol does not exist or has no data."""


class BaseFetcher(ABC):
    """Abstract base class for all market OHLCV data fetchers."""

    @abstractmethod
    def fetch_ohlcv(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        interval: str = "1d",
    ) -> pl.DataFrame:
        """Fetch historical OHLCV data for a stock symbol or market index.

        Args:
            symbol: Ticker code (e.g. 'FPT', 'VCB', 'VNINDEX').
            start_date: Start date in 'YYYY-MM-DD' format.
            end_date: End date in 'YYYY-MM-DD' format.
            interval: Bar interval such as '1d', '1h', '5m'.

        Returns:
            Polars DataFrame matching OHLCV_COLUMNS schema.

        Raises:
            SymbolNotFoundError: If symbol is invalid or returns no rows.
            RateLimitError: If API rate limit persists after retries.
            DataFetchError: For other upstream data fetching failures.
        """


def to_polars_dataframe(raw: Any) -> pl.DataFrame:
    """Convert a Polars or pandas-like tabular object into a Polars DataFrame.

    Args:
        raw: Polars DataFrame, pandas DataFrame, or dict/list convertible by Polars.

    Returns:
        Polars DataFrame instance.
    """
    if isinstance(raw, pl.DataFrame):
        return raw
    if hasattr(raw, "to_dict") and hasattr(raw, "columns"):
        try:
            return pl.from_pandas(raw)
        except Exception:
            return pl.DataFrame({str(col): raw[col].tolist() for col in raw.columns})
    return pl.DataFrame(raw)


def normalize_ohlcv_schema(df: pl.DataFrame, symbol: str) -> pl.DataFrame:
    """Normalize arbitrary OHLCV column names and dtypes to the standard Bronze schema.

    Args:
        df: Raw Polars DataFrame from a data source.
        symbol: Ticker code to attach to the 'symbol' column.

    Returns:
        Polars DataFrame with columns:
        timestamp, open, high, low, close, volume, symbol.

    Raises:
        DataFetchError: If required OHLCV columns are missing.
    """
    normalized_symbol = symbol.strip().upper()
    rename_map: dict[str, str] = {}
    lowered_cols = {col: col.strip().lower() for col in df.columns}
    df = df.rename(lowered_cols)

    if "timestamp" not in df.columns:
        for alias in _TIMESTAMP_ALIASES:
            if alias in df.columns:
                rename_map[alias] = "timestamp"
                break
    if rename_map:
        df = df.rename(rename_map)

    required_base = ("timestamp", "open", "high", "low", "close", "volume")
    missing = [col for col in required_base if col not in df.columns]
    if missing:
        raise DataFetchError(
            f"Thiếu các cột OHLCV bắt buộc cho {normalized_symbol}: {missing}"
        )

    ts_dtype = df.schema["timestamp"]
    if ts_dtype == pl.Utf8:
        ts_expr = pl.col("timestamp").str.to_datetime(strict=False)
    elif ts_dtype == pl.Date:
        ts_expr = pl.col("timestamp").cast(pl.Datetime("us"))
    else:
        ts_expr = pl.col("timestamp").cast(pl.Datetime("us"))

    return df.select(
        [
            ts_expr.alias("timestamp"),
            pl.col("open").cast(pl.Float64),
            pl.col("high").cast(pl.Float64),
            pl.col("low").cast(pl.Float64),
            pl.col("close").cast(pl.Float64),
            pl.col("volume").fill_null(0).cast(pl.Int64),
            pl.lit(normalized_symbol).cast(pl.Utf8).alias("symbol"),
        ]
    ).sort("timestamp")
