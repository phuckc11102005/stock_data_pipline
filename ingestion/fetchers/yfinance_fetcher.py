"""Secondary/fallback OHLCV fetcher built on yfinance."""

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
    BaseFetcher,
    DataFetchError,
    RateLimitError,
    SymbolNotFoundError,
    normalize_ohlcv_schema,
    to_polars_dataframe,
)

logger = logging.getLogger(__name__)

_RATE_LIMIT_KEYWORDS: tuple[str, ...] = (
    "429",
    "rate limit",
    "too many requests",
)


def _classify_yfinance_error(symbol: str, exc: Exception) -> Exception:
    """Classify yfinance exceptions so rate limits retry and bad symbols do not."""
    if isinstance(exc, (RateLimitError, SymbolNotFoundError)):
        return exc
    msg = str(exc).lower()
    if any(keyword in msg for keyword in _RATE_LIMIT_KEYWORDS):
        return RateLimitError(f"Rate limit từ yfinance cho {symbol}: {exc}")
    return exc


def _log_retry_attempt(symbol: str, max_attempts: int) -> Any:
    """Build a tenacity before_sleep callback logging retry attempts."""

    def _callback(retry_state: RetryCallState) -> None:
        wait_seconds = retry_state.next_action.sleep if retry_state.next_action else 0.0
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        logger.warning(
            "Retry fetch yfinance %s sau %.1fs | attempt=%d/%d | error=%s",
            symbol,
            wait_seconds,
            retry_state.attempt_number,
            max_attempts,
            exc,
        )

    return _callback


class YFinanceFetcher(BaseFetcher):
    """Fallback OHLCV fetcher for global/US tickers via yfinance."""

    def __init__(
        self,
        max_retries: int = DEFAULT_RETRY_ATTEMPTS,
        retry_base_seconds: float = 1.0,
    ) -> None:
        """Initialize YFinanceFetcher.

        Args:
            max_retries: Maximum retry attempts on rate-limit or network errors.
            retry_base_seconds: Base delay in seconds for exponential backoff (1->2->4s).
        """
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds

    def _fetch_raw_dataframe(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        interval: str,
    ) -> Any:
        """Call yfinance Ticker.history API and reset index to expose timestamp."""
        try:
            import yfinance as yf
        except ImportError as exc:
            raise DataFetchError(
                "Thư viện 'yfinance' chưa được cài đặt trong môi trường hiện tại."
            ) from exc

        history = yf.Ticker(symbol).history(
            start=start_date,
            end=end_date,
            interval=interval,
        )
        if history is not None and hasattr(history, "reset_index"):
            return history.reset_index()
        return history

    def fetch_ohlcv(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        interval: str = "1d",
    ) -> pl.DataFrame:
        """Fetch historical OHLCV data using yfinance.

        Args:
            symbol: Ticker code (e.g. 'AAPL', 'MSFT', 'VNM.VN').
            start_date: Inclusive start date 'YYYY-MM-DD'.
            end_date: Exclusive/end date 'YYYY-MM-DD'.
            interval: Bar timeframe (default '1d').

        Returns:
            Standardized Polars DataFrame matching OHLCV_COLUMNS.
        """
        normalized_symbol = symbol.strip().upper()
        started_at = time.perf_counter()
        logger.info(
            "Bắt đầu fetch yfinance | symbol=%s | start=%s | end=%s | interval=%s",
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
                raise _classify_yfinance_error(normalized_symbol, exc) from exc

            if raw is None or len(raw) == 0:
                raise SymbolNotFoundError(
                    f"Không tìm thấy dữ liệu yfinance cho mã {normalized_symbol}"
                )

            df = to_polars_dataframe(raw)
            if df.is_empty():
                raise SymbolNotFoundError(
                    f"DataFrame rỗng từ yfinance cho mã {normalized_symbol}"
                )

            return normalize_ohlcv_schema(df, normalized_symbol)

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
                "Lỗi fetch yfinance | symbol=%s | rows=0 | status=failed | elapsed_time=%.3fs | error=%s",
                normalized_symbol,
                elapsed,
                exc,
            )
            raise

        elapsed = time.perf_counter() - started_at
        logger.info(
            "Fetch yfinance thành công | symbol=%s | rows=%d | status=success | elapsed_time=%.3fs",
            normalized_symbol,
            result.height,
            elapsed,
        )
        return result
