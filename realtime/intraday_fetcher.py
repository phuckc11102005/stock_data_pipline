"""HOSE intraday matched-tick fetcher built on vnstock v3 with retry & VND scaling."""

import logging
import time
from typing import Any

import polars as pl
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from ingestion.fetchers.base import (
    DEFAULT_RETRY_ATTEMPTS,
    DataFetchError,
    RateLimitError,
    to_polars_dataframe,
)

logger = logging.getLogger(__name__)

INTRADAY_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "price",
    "volume",
    "match_type",
    "symbol",
)

_THOUSAND_VND_THRESHOLD: float = 1000.0
_VND_MULTIPLIER: float = 1000.0
_RATE_LIMIT_KEYWORDS: tuple[str, ...] = ("429", "rate limit", "too many requests")


def normalize_intraday_ticks(raw: Any, symbol: str) -> pl.DataFrame:
    """Normalize raw vnstock intraday matched-tick records into standard Polars schema."""
    normalized_symbol = symbol.strip().upper()
    if raw is None or len(raw) == 0:
        return pl.DataFrame(
            schema={
                "timestamp": pl.Datetime("us"),
                "price": pl.Float64,
                "volume": pl.Int64,
                "match_type": pl.Utf8,
                "symbol": pl.Utf8,
            }
        )

    df = to_polars_dataframe(raw)
    if df.is_empty():
        return normalize_intraday_ticks(None, normalized_symbol)

    df = df.rename({col: col.strip().lower() for col in df.columns})
    if "timestamp" not in df.columns:
        for alias in ("time", "trading_time", "datetime", "date"):
            if alias in df.columns:
                df = df.rename({alias: "timestamp"})
                break
    if "price" not in df.columns and "close" in df.columns:
        df = df.rename({"close": "price"})
    if "match_type" not in df.columns:
        df = df.with_columns(pl.lit("UNKNOWN").alias("match_type"))

    required = ("timestamp", "price", "volume")
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise DataFetchError(
            f"Thiếu cột intraday bắt buộc cho {normalized_symbol}: {missing}"
        )

    ts_dtype = df.schema["timestamp"]
    if ts_dtype == pl.Utf8:
        ts_expr = pl.col("timestamp").str.to_datetime(strict=False)
    else:
        ts_expr = pl.col("timestamp").cast(pl.Datetime("us"))

    normalized = df.select(
        [
            ts_expr.alias("timestamp"),
            pl.col("price").cast(pl.Float64),
            pl.col("volume").fill_null(0).cast(pl.Int64),
            pl.col("match_type").fill_null("UNKNOWN").cast(pl.Utf8),
            pl.lit(normalized_symbol).cast(pl.Utf8).alias("symbol"),
        ]
    ).filter(pl.col("timestamp").is_not_null() & pl.col("price").is_not_null())

    if normalized.is_empty():
        return normalized

    median_price = normalized.get_column("price").median()
    if (
        isinstance(median_price, (int, float))
        and 0 < float(median_price) < _THOUSAND_VND_THRESHOLD
    ):
        normalized = normalized.with_columns(
            (pl.col("price") * _VND_MULTIPLIER).alias("price")
        )

    return normalized.sort("timestamp")


class HOSEIntradayFetcher:
    """Fetcher for HOSE live intraday matched trades using vnstock v3."""

    def __init__(
        self,
        source: str = "VCI",
        page_size: int = 500,
        max_retries: int = DEFAULT_RETRY_ATTEMPTS,
        retry_base_seconds: float = 1.0,
    ) -> None:
        """Initialize HOSEIntradayFetcher."""
        self.source = source
        self.page_size = page_size
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds

    def _fetch_yfinance_intraday_fallback(self, symbol: str) -> Any:
        """Fallback to Yahoo Finance 1m/5m intraday bars for HOSE (.VN) tickers."""
        import yfinance as yf

        yf_symbol = f"{symbol}.VN"
        history = yf.Ticker(yf_symbol).history(period="1d", interval="5m")
        if history is not None and hasattr(history, "reset_index"):
            return history.reset_index()
        return history

    def _fetch_raw_intraday(self, symbol: str) -> Any:
        """Call vnstock intraday API (v3/v6) with automatic yfinance .VN fallback."""
        try:
            import vnstock
        except ImportError:
            return self._fetch_yfinance_intraday_fallback(symbol)

        if hasattr(vnstock, "Vnstock"):
            stock = vnstock.Vnstock().stock(symbol=symbol, source=self.source)
            return stock.quote.intraday(symbol=symbol, page_size=self.page_size)

        if hasattr(vnstock, "Market"):
            try:
                market = vnstock.Market(source=self.source.lower())
                return market.equity(symbol).intraday(limit=self.page_size)
            except Exception as exc:
                logger.warning(
                    "vnstock v6 intraday chưa sẵn sàng cho %s (%s) — fallback sang yfinance .VN",
                    symbol,
                    exc,
                )
                return self._fetch_yfinance_intraday_fallback(symbol)

        return self._fetch_yfinance_intraday_fallback(symbol)

    def fetch_intraday(self, symbol: str) -> pl.DataFrame:
        """Fetch and normalize recent intraday ticks for one HOSE ticker."""
        normalized_symbol = symbol.strip().upper()
        started = time.perf_counter()

        def _once() -> pl.DataFrame:
            try:
                raw = self._fetch_raw_intraday(normalized_symbol)
            except Exception as exc:
                msg = str(exc).lower()
                if any(k in msg for k in _RATE_LIMIT_KEYWORDS):
                    raise RateLimitError(
                        f"Rate limit intraday cho {normalized_symbol}: {exc}"
                    ) from exc
                raise
            return normalize_intraday_ticks(raw, normalized_symbol)

        retrying = Retrying(
            stop=stop_after_attempt(self.max_retries),
            wait=wait_exponential(multiplier=self.retry_base_seconds, exp_base=2),
            retry=retry_if_exception_type(
                (RateLimitError, ConnectionError, TimeoutError, OSError)
            ),
            reraise=True,
        )

        result: pl.DataFrame = retrying(_once)
        elapsed = time.perf_counter() - started
        logger.info(
            "Fetch intraday HOSE | symbol=%s | ticks=%d | elapsed_time=%.3fs",
            normalized_symbol,
            result.height,
            elapsed,
        )
        return result
