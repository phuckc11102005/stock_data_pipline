"""Entrypoint for Silver -> Gold indicator computation, signal detection, and DB upsert."""

import argparse
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from config.settings import settings
from config.symbols import load_symbols_config
from ingestion.storage.minio_client import SILVER_BUCKET, MinIOClient
from processing.cleaners.silver_transformer import (
    add_session_change_columns,
    deduplicate_and_sort,
)
from processing.indicators.moving_averages import add_moving_averages
from processing.indicators.oscillators import add_oscillators
from processing.indicators.volume import add_volume_indicators
from processing.signals.detector import detect_signals
from processing.storage.postgres_writer import PostgresGoldWriter

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GoldItemResult:
    """Execution summary for one symbol in the Silver -> Gold pipeline."""

    symbol: str
    status: str
    indicator_rows: int
    signal_rows: int
    elapsed_time: float
    error: str | None = None


def compute_all_indicators(df: pl.DataFrame) -> pl.DataFrame:
    """Compute all Gold technical indicators per symbol on a Silver DataFrame.

    Recomputes prev_close and pct_change across month boundaries before adding
    SMA 20/50/200, EMA 12/26, RSI 14, MACD (12/26/9), Bollinger Bands (20/2),
    and Volume SMA 20 / Volume Ratio.
    """
    if df.is_empty():
        return df

    cleaned = deduplicate_and_sort(df)
    cleaned = add_session_change_columns(cleaned)

    parts: list[pl.DataFrame] = []
    for _, group in cleaned.partition_by("symbol", as_dict=True).items():
        ordered = group.sort("timestamp")
        enriched = add_moving_averages(ordered)
        enriched = add_oscillators(enriched)
        enriched = add_volume_indicators(enriched)
        parts.append(enriched)

    return pl.concat(parts, how="vertical").sort(["symbol", "timestamp"])


def run_gold(
    symbols_path: Path | str | None = None,
    symbols_override: list[str] | None = None,
    storage: MinIOClient | None = None,
    writer: PostgresGoldWriter | None = None,
    latest_signals_only: bool = False,
) -> list[GoldItemResult]:
    """Read Silver partitions per HOSE symbol, calculate Gold indicators/signals, and upsert DB.

    Args:
        symbols_path: Optional path to symbols YAML file.
        symbols_override: Optional list of ticker symbols to process.
        storage: Optional injectable MinIOClient.
        writer: Optional injectable PostgresGoldWriter.
        latest_signals_only: When True, only detect signals for the newest trading session.

    Returns:
        List of GoldItemResult entries.
    """
    cfg = load_symbols_config(symbols_path)
    symbols = cfg.all_symbols
    if symbols_override:
        allowed = {s.strip().upper() for s in symbols_override}
        symbols = [s for s in symbols if s in allowed]

    minio_client = storage or MinIOClient()
    db_writer = writer or PostgresGoldWriter()
    logger.info("Bắt đầu Silver -> Gold pipeline | symbols=%d", len(symbols))

    results: list[GoldItemResult] = []
    for symbol in symbols:
        started_at = time.perf_counter()
        try:
            silver_keys = [
                key
                for key in minio_client.list_objects(
                    bucket=SILVER_BUCKET,
                    prefix=f"{symbol}/",
                )
                if key.endswith(".parquet")
            ]
            if not silver_keys:
                raise FileNotFoundError(
                    f"Không tìm thấy dữ liệu Silver Parquet nào cho mã {symbol}."
                )

            frames = [
                minio_client.download_parquet(bucket=SILVER_BUCKET, path=key)
                for key in silver_keys
            ]
            combined = pl.concat(frames, how="vertical")
            indicators_df = compute_all_indicators(combined)
            signals_df = detect_signals(
                indicators_df,
                latest_only=latest_signals_only,
                hose_limit_pct=cfg.market.price_limit_pct - 0.5,
            )

            ind_count = db_writer.upsert_indicators(indicators_df)
            sig_count = db_writer.upsert_signals(signals_df)
            elapsed = time.perf_counter() - started_at

            logger.info(
                "Gold pipeline thành công | symbol=%s | indicators=%d | signals=%d | elapsed_time=%.3fs",
                symbol,
                ind_count,
                sig_count,
                elapsed,
            )
            results.append(
                GoldItemResult(
                    symbol=symbol,
                    status="success",
                    indicator_rows=ind_count,
                    signal_rows=sig_count,
                    elapsed_time=elapsed,
                )
            )
        except Exception as exc:
            elapsed = time.perf_counter() - started_at
            logger.error(
                "Gold pipeline thất bại cho %s | elapsed_time=%.3fs | error=%s",
                symbol,
                elapsed,
                exc,
            )
            results.append(
                GoldItemResult(
                    symbol=symbol,
                    status="failed",
                    indicator_rows=0,
                    signal_rows=0,
                    elapsed_time=elapsed,
                    error=str(exc),
                )
            )

    success_count = sum(1 for r in results if r.status == "success")
    logger.info(
        "Hoàn tất Silver -> Gold | success=%d | failed=%d",
        success_count,
        len(results) - success_count,
    )
    return results


def _build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for running Silver -> Gold manually."""
    parser = argparse.ArgumentParser(
        description="Run Silver -> Gold indicators & signals pipeline for HOSE."
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Chỉ chạy cho danh sách mã cụ thể (VD: --symbols VNINDEX VCB FPT).",
    )
    parser.add_argument(
        "--latest-signals-only",
        action="store_true",
        help="Chỉ ghi tín hiệu của phiên giao dịch mới nhất.",
    )
    return parser


def main() -> None:
    """CLI entrypoint for python -m processing.run_gold."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    args = _build_arg_parser().parse_args()
    run_gold(
        symbols_override=args.symbols,
        latest_signals_only=args.latest_signals_only,
    )


if __name__ == "__main__":
    main()
