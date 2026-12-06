"""Benchmark processing performance: 50 HOSE symbols x 2 years (~500 sessions/symbol).

Target (PROC-10 / Non-Functional Requirements):
- Total processing time for 50 symbols x 2 years < 60 seconds.
- Single symbol processing time < 30 seconds.
"""

import math
import time
from datetime import datetime, timedelta

import polars as pl

from processing.cleaners.silver_transformer import transform_bronze_to_silver
from processing.run_gold import compute_all_indicators
from processing.signals.detector import detect_signals

NUM_SYMBOLS: int = 50
SESSIONS_PER_SYMBOL: int = 500
TARGET_TOTAL_SECONDS: float = 60.0
TARGET_SINGLE_SYMBOL_SECONDS: float = 30.0


def generate_synthetic_hose_dataset(
    num_symbols: int = NUM_SYMBOLS,
    sessions: int = SESSIONS_PER_SYMBOL,
) -> list[pl.DataFrame]:
    """Generate deterministic synthetic HOSE OHLCV DataFrames (prices in VND)."""
    trading_dates: list[datetime] = []
    dt = datetime(2024, 10, 1, 15, 0)
    while len(trading_dates) < sessions:
        if dt.weekday() < 5:
            trading_dates.append(dt)
        dt += timedelta(days=1)

    frames: list[pl.DataFrame] = []
    for idx in range(num_symbols):
        symbol = f"HOSE{idx + 1:02d}"
        base_price = 20_000.0 + idx * 1_500.0
        opens: list[float] = []
        highs: list[float] = []
        lows: list[float] = []
        closes: list[float] = []
        volumes: list[int] = []

        price = base_price
        for step in range(sessions):
            wave = math.sin((step + idx) / 11.0) * 0.025 + math.cos(step / 37.0) * 0.01
            open_p = price
            close_p = max(1_000.0, round(open_p * (1.0 + wave), 1))
            high_p = round(max(open_p, close_p) * 1.012, 1)
            low_p = round(min(open_p, close_p) * 0.988, 1)
            vol = 1_000_000 + ((step * 37 + idx * 13) % 25) * 120_000
            if step % 45 == 0:
                vol *= 4
            opens.append(open_p)
            highs.append(high_p)
            lows.append(low_p)
            closes.append(close_p)
            volumes.append(vol)
            price = close_p

        frames.append(
            pl.DataFrame(
                {
                    "timestamp": trading_dates,
                    "open": opens,
                    "high": highs,
                    "low": lows,
                    "close": closes,
                    "volume": volumes,
                    "symbol": [symbol] * sessions,
                }
            )
        )
    return frames


def run_benchmark(
    num_symbols: int = NUM_SYMBOLS,
    sessions: int = SESSIONS_PER_SYMBOL,
) -> dict[str, float]:
    """Run Bronze -> Silver -> Gold indicators -> Signals benchmark and report timings."""
    raw_frames = generate_synthetic_hose_dataset(
        num_symbols=num_symbols,
        sessions=sessions,
    )

    silver_elapsed = 0.0
    indicator_elapsed = 0.0
    signal_elapsed = 0.0
    max_single_symbol = 0.0
    total_signals = 0

    total_start = time.perf_counter()
    for raw_df in raw_frames:
        sym_start = time.perf_counter()

        t0 = time.perf_counter()
        silver_df = transform_bronze_to_silver(raw_df)
        silver_elapsed += time.perf_counter() - t0

        t1 = time.perf_counter()
        gold_df = compute_all_indicators(silver_df)
        indicator_elapsed += time.perf_counter() - t1

        t2 = time.perf_counter()
        signals_df = detect_signals(gold_df)
        signal_elapsed += time.perf_counter() - t2

        total_signals += signals_df.height
        sym_time = time.perf_counter() - sym_start
        max_single_symbol = max(max_single_symbol, sym_time)

    total_elapsed = time.perf_counter() - total_start

    print("=" * 64)
    print(
        f"BENCHMARK: {num_symbols} mã HOSE x {sessions} phiên ({num_symbols * sessions:,} dòng)"
    )
    print("=" * 64)
    print(f"  1. Bronze -> Silver cleaning : {silver_elapsed:.3f}s")
    print(f"  2. Indicators (Polars)       : {indicator_elapsed:.3f}s")
    print(f"  3. Signal detection (9 loại) : {signal_elapsed:.3f}s")
    print("-" * 64)
    print(
        f"  Tổng thời gian               : {total_elapsed:.3f}s (mục tiêu < {TARGET_TOTAL_SECONDS:.0f}s)"
    )
    print(
        f"  Chậm nhất / 1 mã             : {max_single_symbol:.3f}s (mục tiêu < {TARGET_SINGLE_SYMBOL_SECONDS:.0f}s)"
    )
    print(f"  Tổng tín hiệu phát hiện      : {total_signals:,}")
    print("=" * 64)

    assert (
        total_elapsed < TARGET_TOTAL_SECONDS
    ), f"Benchmark vượt mục tiêu 60s: {total_elapsed:.2f}s"
    assert (
        max_single_symbol < TARGET_SINGLE_SYMBOL_SECONDS
    ), f"Xử lý 1 mã vượt mục tiêu 30s: {max_single_symbol:.2f}s"

    return {
        "silver_seconds": silver_elapsed,
        "indicator_seconds": indicator_elapsed,
        "signal_seconds": signal_elapsed,
        "total_seconds": total_elapsed,
        "max_single_symbol_seconds": max_single_symbol,
        "total_signals": float(total_signals),
    }


if __name__ == "__main__":
    run_benchmark()
