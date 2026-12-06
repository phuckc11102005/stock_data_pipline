"""Unit tests for ingestion/run_ingestion.py orchestration entrypoint."""

from datetime import date, datetime
from pathlib import Path

import polars as pl
from pytest_mock import MockerFixture

from ingestion.fetchers.base import BaseFetcher, SymbolNotFoundError
from ingestion.run_ingestion import resolve_date_range, run_ingestion


class _StubFetcher(BaseFetcher):
    """Deterministic stub fetcher for pipeline orchestration tests."""

    def __init__(self, fail_symbols: set[str] | None = None) -> None:
        self.fail_symbols = fail_symbols or set()
        self.calls: list[tuple[str, str, str, str]] = []

    def fetch_ohlcv(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        interval: str = "1d",
    ) -> pl.DataFrame:
        self.calls.append((symbol, start_date, end_date, interval))
        if symbol in self.fail_symbols:
            raise SymbolNotFoundError(f"Missing {symbol}")
        return pl.DataFrame(
            {
                "timestamp": [datetime(2026, 10, 22, 15, 0)],
                "open": [95000.0],
                "high": [96500.0],
                "low": [94500.0],
                "close": [96000.0],
                "volume": [1_500_000],
                "symbol": [symbol],
            }
        )


def test_resolve_date_range_daily_and_backfill() -> None:
    """resolve_date_range uses 30-day window for daily and 730-day for backfill."""
    ref = date(2026, 10, 23)
    daily_start, daily_end = resolve_date_range(None, None, False, ref)
    assert daily_start == "2026-09-23"
    assert daily_end == "2026-10-23"

    bf_start, bf_end = resolve_date_range(None, None, True, ref)
    assert bf_start == "2024-10-23"
    assert bf_end == "2026-10-23"


def test_run_ingestion_validates_and_uploads_bronze(
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    """run_ingestion fetches configured HOSE symbols and uploads to Bronze."""
    symbols_yaml = tmp_path / "symbols.yaml"
    symbols_yaml.write_text(
        """
market:
  exchange: HOSE
  interval: 1d
indices:
  - symbol: VNINDEX
    name: VN-Index
    source: vnstock
watchlist:
  - symbol: FPT
    name: FPT Corp
    source: vnstock
  - symbol: BAD
    name: Broken Ticker
    source: vnstock
""".strip(),
        encoding="utf-8",
    )

    stub_fetcher = _StubFetcher(fail_symbols={"BAD"})
    mock_storage = mocker.MagicMock()
    mock_storage.upload_parquet.side_effect = lambda df, bucket, path: (
        f"minio://{bucket}/{path}"
    )

    results = run_ingestion(
        run_date=date(2026, 10, 23),
        symbols_path=symbols_yaml,
        vnstock_fetcher=stub_fetcher,
        yfinance_fetcher=stub_fetcher,
        storage=mock_storage,
        request_delay=0.0,
    )

    assert len(results) == 3
    by_symbol = {r.symbol: r for r in results}
    assert by_symbol["VNINDEX"].status == "success"
    assert (
        by_symbol["VNINDEX"].bronze_uri
        == "minio://bronze/VNINDEX/2026-10-23/raw.parquet"
    )
    assert by_symbol["FPT"].status == "success"
    assert by_symbol["FPT"].bronze_uri == "minio://bronze/FPT/2026-10-23/raw.parquet"
    assert by_symbol["BAD"].status == "failed"
    assert mock_storage.upload_parquet.call_count == 2
