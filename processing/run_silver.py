"""Entrypoint for running the Bronze -> Silver cleaning pipeline for HOSE."""

import argparse
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from config.settings import settings
from config.symbols import load_symbols_config
from ingestion.storage.minio_client import BRONZE_BUCKET, SILVER_BUCKET, MinIOClient
from processing.cleaners.silver_transformer import (
    save_silver_partitioned,
    transform_bronze_to_silver,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SilverItemResult:
    """Summary of transforming Bronze data into Silver partitions for one symbol."""

    symbol: str
    status: str
    rows: int
    silver_uris: list[str] = field(default_factory=list)
    elapsed_time: float = 0.0
    error: str | None = None


def select_latest_bronze_object(object_keys: list[str]) -> str | None:
    """Select the newest Bronze raw.parquet object key (ISO dates sort chronologically)."""
    parquet_keys = [key for key in object_keys if key.endswith(".parquet")]
    if not parquet_keys:
        return None
    return sorted(parquet_keys)[-1]


def run_silver(
    symbols_path: Path | str | None = None,
    symbols_override: list[str] | None = None,
    storage: MinIOClient | None = None,
    assume_utc: bool = False,
) -> list[SilverItemResult]:
    """Read latest Bronze Parquet files per configured symbol and write Silver partitions.

    Args:
        symbols_path: Optional path to symbols YAML file.
        symbols_override: Optional subset of ticker codes to process.
        storage: Optional injectable MinIOClient instance.
        assume_utc: Whether naive Bronze timestamps should be interpreted as UTC.

    Returns:
        List of SilverItemResult objects, one per processed symbol.
    """
    cfg = load_symbols_config(symbols_path)
    symbols = cfg.all_symbols
    if symbols_override:
        allowed = {s.strip().upper() for s in symbols_override}
        symbols = [s for s in symbols if s in allowed]

    minio_client = storage or MinIOClient()
    logger.info("Bắt đầu Bronze -> Silver pipeline | symbols=%d", len(symbols))

    results: list[SilverItemResult] = []
    for symbol in symbols:
        started_at = time.perf_counter()
        try:
            bronze_keys = minio_client.list_objects(
                bucket=BRONZE_BUCKET,
                prefix=f"{symbol}/",
            )
            latest_key = select_latest_bronze_object(bronze_keys)
            if latest_key is None:
                raise FileNotFoundError(
                    f"Không tìm thấy file Bronze Parquet nào cho mã {symbol}."
                )

            bronze_df = minio_client.download_parquet(
                bucket=BRONZE_BUCKET,
                path=latest_key,
            )
            silver_df = transform_bronze_to_silver(
                bronze_df,
                symbol=symbol,
                assume_utc=assume_utc,
            )
            uris = save_silver_partitioned(
                silver_df,
                storage=minio_client,
                bucket=SILVER_BUCKET,
            )
            elapsed = time.perf_counter() - started_at
            logger.info(
                "Transform Silver thành công | symbol=%s | rows=%d | partitions=%d | elapsed_time=%.3fs",
                symbol,
                silver_df.height,
                len(uris),
                elapsed,
            )
            results.append(
                SilverItemResult(
                    symbol=symbol,
                    status="success",
                    rows=silver_df.height,
                    silver_uris=uris,
                    elapsed_time=elapsed,
                )
            )
        except Exception as exc:
            elapsed = time.perf_counter() - started_at
            logger.error(
                "Transform Silver thất bại cho %s | elapsed_time=%.3fs | error=%s",
                symbol,
                elapsed,
                exc,
            )
            results.append(
                SilverItemResult(
                    symbol=symbol,
                    status="failed",
                    rows=0,
                    silver_uris=[],
                    elapsed_time=elapsed,
                    error=str(exc),
                )
            )

    success_count = sum(1 for item in results if item.status == "success")
    failed_count = len(results) - success_count
    logger.info(
        "Hoàn tất Bronze -> Silver | success=%d | failed=%d",
        success_count,
        failed_count,
    )
    return results


def _build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for running Silver transformation manually."""
    parser = argparse.ArgumentParser(
        description="Run Bronze -> Silver OHLCV cleaning pipeline for HOSE."
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Chỉ xử lý danh sách mã cụ thể (VD: --symbols VNINDEX VCB FPT).",
    )
    return parser


def main() -> None:
    """CLI entrypoint for python -m processing.run_silver."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    args = _build_arg_parser().parse_args()
    run_silver(symbols_override=args.symbols)


if __name__ == "__main__":
    main()
