"""Entrypoint for running the HOSE OHLCV Bronze ingestion pipeline."""

import argparse
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from config.settings import settings
from config.symbols import AllowedSource, SymbolEntry, load_symbols_config
from ingestion.fetchers.base import BaseFetcher
from ingestion.fetchers.vnstock_fetcher import VNStockFetcher
from ingestion.fetchers.yfinance_fetcher import YFinanceFetcher
from ingestion.storage.minio_client import (
    BRONZE_BUCKET,
    MinIOClient,
    build_bronze_path,
)
from ingestion.validators import validate_ohlcv

logger = logging.getLogger(__name__)

ICT_TIMEZONE = timezone(timedelta(hours=7))
DEFAULT_DAILY_LOOKBACK_DAYS: int = 30
DEFAULT_BACKFILL_LOOKBACK_DAYS: int = 730


@dataclass(frozen=True)
class IngestionItemResult:
    """Summary of ingesting a single ticker into the Bronze Layer."""

    symbol: str
    status: str
    rows: int
    bronze_uri: str | None
    elapsed_time: float
    error: str | None = None


def vietnam_today() -> date:
    """Return the current calendar date in Vietnam timezone (UTC+7)."""
    return datetime.now(ICT_TIMEZONE).date()


def resolve_date_range(
    start_date: str | None,
    end_date: str | None,
    backfill: bool,
    reference_date: date,
) -> tuple[str, str]:
    """Resolve start/end date strings for daily or 2-year backfill runs."""
    resolved_end = end_date or reference_date.isoformat()
    if start_date:
        resolved_start = start_date
    else:
        lookback = (
            DEFAULT_BACKFILL_LOOKBACK_DAYS if backfill else DEFAULT_DAILY_LOOKBACK_DAYS
        )
        end_dt = date.fromisoformat(resolved_end)
        resolved_start = (end_dt - timedelta(days=lookback)).isoformat()
    return resolved_start, resolved_end


def run_ingestion(
    start_date: str | None = None,
    end_date: str | None = None,
    backfill: bool = False,
    run_date: date | None = None,
    symbols_path: Path | str | None = None,
    symbols_override: list[str] | None = None,
    vnstock_fetcher: BaseFetcher | None = None,
    yfinance_fetcher: BaseFetcher | None = None,
    storage: MinIOClient | None = None,
    request_delay: float = 0.5,
) -> list[IngestionItemResult]:
    """Fetch, validate, and upload OHLCV Parquet data to MinIO Bronze Layer.

    Args:
        start_date: Optional inclusive start date 'YYYY-MM-DD'.
        end_date: Optional inclusive end date 'YYYY-MM-DD'.
        backfill: When True and start_date is omitted, fetches 2 years (~730 days).
        run_date: Partition date for Bronze path (defaults to today in UTC+7).
        symbols_path: Optional path to symbols YAML file.
        symbols_override: Optional subset of symbols to process.
        vnstock_fetcher: Optional injectable VNStockFetcher instance.
        yfinance_fetcher: Optional injectable YFinanceFetcher instance.
        storage: Optional injectable MinIOClient instance.
        request_delay: Sleep duration in seconds between consecutive API calls.

    Returns:
        List of IngestionItemResult entries, one per processed symbol.
    """
    cfg = load_symbols_config(symbols_path)
    partition_date = run_date or vietnam_today()
    resolved_start, resolved_end = resolve_date_range(
        start_date=start_date,
        end_date=end_date,
        backfill=backfill,
        reference_date=partition_date,
    )

    entries: list[SymbolEntry] = [*cfg.indices, *cfg.watchlist]
    if symbols_override:
        allowed = {s.strip().upper() for s in symbols_override}
        entries = [entry for entry in entries if entry.symbol in allowed]

    fetchers: dict[AllowedSource, BaseFetcher] = {
        "vnstock": vnstock_fetcher
        or VNStockFetcher(
            index_symbols=set(cfg.index_symbols),
            request_delay=request_delay,
        ),
        "yfinance": yfinance_fetcher or YFinanceFetcher(),
    }
    minio_client = storage or MinIOClient()

    logger.info(
        "Bắt đầu Bronze ingestion | symbols=%d | range=%s..%s | interval=%s | backfill=%s",
        len(entries),
        resolved_start,
        resolved_end,
        cfg.market.interval,
        backfill,
    )

    results: list[IngestionItemResult] = []
    for idx, entry in enumerate(entries):
        if idx > 0 and request_delay > 0:
            time.sleep(request_delay)

        item_start = time.perf_counter()
        fetcher = fetchers[entry.source]
        try:
            df = fetcher.fetch_ohlcv(
                symbol=entry.symbol,
                start_date=resolved_start,
                end_date=resolved_end,
                interval=cfg.market.interval,
            )
            validated = validate_ohlcv(df)
            bronze_path = build_bronze_path(entry.symbol, partition_date)
            uri = minio_client.upload_parquet(
                df=validated,
                bucket=BRONZE_BUCKET,
                path=bronze_path,
            )
            elapsed = time.perf_counter() - item_start
            results.append(
                IngestionItemResult(
                    symbol=entry.symbol,
                    status="success",
                    rows=validated.height,
                    bronze_uri=uri,
                    elapsed_time=elapsed,
                )
            )
        except Exception as exc:
            elapsed = time.perf_counter() - item_start
            logger.error(
                "Ingestion thất bại cho %s | elapsed_time=%.3fs | error=%s",
                entry.symbol,
                elapsed,
                exc,
            )
            results.append(
                IngestionItemResult(
                    symbol=entry.symbol,
                    status="failed",
                    rows=0,
                    bronze_uri=None,
                    elapsed_time=elapsed,
                    error=str(exc),
                )
            )

    success_count = sum(1 for item in results if item.status == "success")
    failed_count = len(results) - success_count
    total_rows = sum(item.rows for item in results)
    logger.info(
        "Hoàn tất Bronze ingestion | success=%d | failed=%d | total_rows=%d",
        success_count,
        failed_count,
        total_rows,
    )
    return results


def _build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for running ingestion manually."""
    parser = argparse.ArgumentParser(
        description="Run HOSE stock OHLCV ingestion into MinIO Bronze Layer."
    )
    parser.add_argument("--start-date", type=str, default=None)
    parser.add_argument("--end-date", type=str, default=None)
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Kéo dữ liệu lịch sử 2 năm gần nhất (~730 ngày).",
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Chỉ chạy cho danh sách mã cụ thể (VD: --symbols VNINDEX VCB FPT).",
    )
    return parser


def main() -> None:
    """CLI entrypoint for python -m ingestion.run_ingestion."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    args = _build_arg_parser().parse_args()
    run_ingestion(
        start_date=args.start_date,
        end_date=args.end_date,
        backfill=args.backfill,
        symbols_override=args.symbols,
    )


if __name__ == "__main__":
    main()
