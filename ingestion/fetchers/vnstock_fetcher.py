"""HOSE / Vietnam stock market fetcher built on vnstock v3."""

import logging
import time
from typing import Any

import polars as pl
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from ingestion.fetchers.base import (
    DEFAULT_RETRY_ATTEMPTS,
    INDEX_SYMBOLS,
    BaseFetcher,
    RateLimitError,
    SymbolNotFoundError,
    normalize_ohlcv_schema,
    to_polars_dataframe,
)

logger = logging.getLogger(__name__)

_PRICE_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close")
_THOUSAND_VND_THRESHOLD: float = 1000.0
_VND_MULTIPLIER: float = 1000.0
_RATE_LIMIT_KEYWORDS: tuple[str, ...] = (
    "429",
    "rate limit",
    "too many requests",
    "quota",
)
_NOT_FOUND_KEYWORDS: tuple[str, ...] = (
    "not found",
    "invalid symbol",
    "no data",
    "không tìm thấy",
)


def _classify_upstream_error(symbol: str, exc: Exception) -> Exception:
    """Map raw upstream library exceptions into typed fetcher exceptions."""
    if isinstance(exc, (RateLimitError, SymbolNotFoundError)):
        return exc
    msg = str(exc).lower()
    if any(keyword in msg for keyword in _RATE_LIMIT_KEYWORDS):
        return RateLimitError(f"Rate limit khi fetch {symbol}: {exc}")
    if any(keyword in msg for keyword in _NOT_FOUND_KEYWORDS):
        return SymbolNotFoundError(f"Không tìm thấy mã {symbol}: {exc}")
    return exc


def _log_retry_attempt(symbol: str, max_attempts: int) -> Any:
    """Build a tenacity before_sleep callback that logs each retry clearly."""

    def _callback(retry_state: RetryCallState) -> None:
        wait_seconds = retry_state.next_action.sleep if retry_state.next_action else 0.0
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        logger.warning(
            "Retry fetch %s sau %.1fs | attempt=%d/%d | error=%s",
            symbol,
            wait_seconds,
            retry_state.attempt_number,
            max_attempts,
            exc,
        )

    return _callback


class VNStockFetcher(BaseFetcher):
    """Fetcher for HOSE equities and Vietnamese market indices using vnstock."""

    def __init__(
        self,
        source: str = "VCI",
        max_retries: int = DEFAULT_RETRY_ATTEMPTS,
        retry_base_seconds: float = 1.0,
        request_delay: float = 0.5,
        index_symbols: set[str] | frozenset[str] | None = None,
    ) -> None:
        """Initialize VNStockFetcher.

        Args:
            source: Upstream vnstock data provider (e.g. 'VCI', 'TCBS').
            max_retries: Maximum retry attempts on transient/rate-limit errors.
            retry_base_seconds: Base delay in seconds for exponential backoff (1->2->4s).
            request_delay: Optional delay between consecutive requests in batch mode.
            index_symbols: Market index codes whose values must not be scaled to VND.
        """
        self.source = source
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self.request_delay = request_delay
        self.index_symbols: frozenset[str] = (
            frozenset(s.strip().upper() for s in index_symbols)
            if index_symbols is not None
            else INDEX_SYMBOLS
        )

    def _fetch_yfinance_hose_fallback(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        interval: str,
    ) -> Any:
        """Fallback to Yahoo Finance (.VN suffix) when vnstock credentials are unavailable."""
        import yfinance as yf

        yf_symbol_map = {
            "VNINDEX": "^VNINDEX.VN",
            "VN30": "E1VFVN30.VN",
        }
        yf_symbol = yf_symbol_map.get(symbol, f"{symbol}.VN")
        logger.info(
            "Fallback sang yfinance cho mã HOSE %s -> %s",
            symbol,
            yf_symbol,
        )
        history = yf.Ticker(yf_symbol).history(
            start=start_date,
            end=end_date,
            interval=interval,
        )
        if history is not None and hasattr(history, "reset_index"):
            return history.reset_index()
        return history

    def _fetch_raw_dataframe(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        interval: str,
    ) -> Any:
        """Call vnstock (v6 Market or v3 Vnstock) with automatic yfinance .VN fallback."""
        try:
            import vnstock
        except ImportError:
            return self._fetch_yfinance_hose_fallback(
                symbol, start_date, end_date, interval
            )

        # Support vnstock v3 API if installed
        if hasattr(vnstock, "Vnstock"):
            stock = vnstock.Vnstock().stock(symbol=symbol, source=self.source)
            return stock.quote.history(
                start=start_date,
                end=end_date,
                interval=interval,
            )

        # Support vnstock v6+ Market API when broker credentials are configured
        if hasattr(vnstock, "Market"):
            try:
                market = vnstock.Market(source=self.source.lower())
                asset = (
                    market.index(symbol)
                    if symbol in self.index_symbols
                    else market.equity(symbol)
                )
                return asset.ohlcv(start=start_date, end=end_date, interval=interval)
            except Exception as exc:
                logger.warning(
                    "vnstock v6 chưa sẵn sàng cho %s (%s) — tự động fallback sang yfinance .VN",
                    symbol,
                    exc,
                )
                return self._fetch_yfinance_hose_fallback(
                    symbol, start_date, end_date, interval
                )

        return self._fetch_yfinance_hose_fallback(
            symbol, start_date, end_date, interval
        )

    def _normalize_vnd_price_units(
        self,
        df: pl.DataFrame,
        symbol: str,
    ) -> pl.DataFrame:
        """Normalize HOSE stock prices from thousand-VND to full VND when needed.

        Market indices (VNINDEX, VN30, ...) are kept in index points unchanged.
        """
        if symbol in self.index_symbols or df.is_empty():
            return df

        valid_closes = df.get_column("close").drop_nulls()
        if valid_closes.is_empty():
            return df

        median_close = valid_closes.median()
        if (
            isinstance(median_close, (int, float))
            and 0 < float(median_close) < _THOUSAND_VND_THRESHOLD
        ):
            logger.debug(
                "Chuẩn hoá đơn vị giá x1000 (nghìn đồng -> VNĐ) cho %s | median_close=%.2f",
                symbol,
                float(median_close),
            )
            return df.with_columns(
                [(pl.col(col) * _VND_MULTIPLIER).alias(col) for col in _PRICE_COLUMNS]
            )
        return df

    def fetch_ohlcv(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        interval: str = "1d",
    ) -> pl.DataFrame:
        """Fetch historical OHLCV data for a HOSE ticker or Vietnamese index.

        Args:
            symbol: Ticker code such as 'VCB', 'FPT', 'VNINDEX'.
            start_date: Inclusive start date 'YYYY-MM-DD'.
            end_date: Inclusive end date 'YYYY-MM-DD'.
            interval: Bar timeframe (default '1d').

        Returns:
            Standardized Polars DataFrame with VND prices for equities.
        """
        normalized_symbol = symbol.strip().upper()
        started_at = time.perf_counter()
        logger.info(
            "Bắt đầu fetch vnstock | symbol=%s | start=%s | end=%s | interval=%s",
            normalized_symbol,
            start_date,
            end_date,
            interval,
        )

        def _execute_once() -> pl.DataFrame:
            try:
                raw = self._fetch_raw_dataframe(
                    normalized_symbol, start_date, end_date, interval
                )
            except Exception as exc:
                raise _classify_upstream_error(normalized_symbol, exc) from exc

            if raw is None or len(raw) == 0:
                raise SymbolNotFoundError(
                    f"Không có dữ liệu OHLCV từ vnstock cho mã {normalized_symbol}"
                )

            df = to_polars_dataframe(raw)
            if df.is_empty():
                raise SymbolNotFoundError(
                    f"DataFrame rỗng từ vnstock cho mã {normalized_symbol}"
                )

            normalized_df = normalize_ohlcv_schema(df, normalized_symbol)
            return self._normalize_vnd_price_units(normalized_df, normalized_symbol)

        retrying = Retrying(
            stop=stop_after_attempt(self.max_retries),
            wait=wait_exponential(
                multiplier=self.retry_base_seconds,
                exp_base=2,
            ),
            retry=retry_if_exception_type(
                (RateLimitError, ConnectionError, TimeoutError, OSError)
            ),
            before_sleep=_log_retry_attempt(normalized_symbol, self.max_retries),
            reraise=True,
        )

        try:
            result: pl.DataFrame = retrying(_execute_once)
        except Exception as exc:
            elapsed = time.perf_counter() - started_at
            logger.error(
                "Lỗi fetch vnstock | symbol=%s | rows=0 | status=failed | elapsed_time=%.3fs | error=%s",
                normalized_symbol,
                elapsed,
                exc,
            )
            raise

        elapsed = time.perf_counter() - started_at
        logger.info(
            "Fetch vnstock thành công | symbol=%s | rows=%d | status=success | elapsed_time=%.3fs",
            normalized_symbol,
            result.height,
            elapsed,
        )
        return result
