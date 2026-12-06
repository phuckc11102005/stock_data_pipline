"""Trading signal detector (7 classic TA signals + HOSE ceiling/floor alerts)."""

from enum import StrEnum

import polars as pl

HOSE_LIMIT_THRESHOLD_PCT: float = 6.5
RSI_OVERSOLD_THRESHOLD: float = 30.0
RSI_OVERBOUGHT_THRESHOLD: float = 70.0
VOLUME_SPIKE_THRESHOLD: float = 2.0
HIGH_STRENGTH_VOL_MOVE_PCT: float = 3.0

SIGNAL_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "symbol",
    "signal_type",
    "signal_strength",
    "close_price",
    "pct_change",
    "description",
)


class SignalType(StrEnum):
    """Canonical trading signal identifiers stored in stock_signals."""

    GOLDEN_CROSS = "GOLDEN_CROSS"
    DEATH_CROSS = "DEATH_CROSS"
    RSI_OVERSOLD = "RSI_OVERSOLD"
    RSI_OVERBOUGHT = "RSI_OVERBOUGHT"
    VOLUME_SPIKE = "VOLUME_SPIKE"
    BB_BREAKOUT_UPPER = "BB_BREAKOUT_UPPER"
    BB_BREAKOUT_LOWER = "BB_BREAKOUT_LOWER"
    HOSE_CEILING = "HOSE_CEILING"
    HOSE_FLOOR = "HOSE_FLOOR"


def _empty_signals_df(ts_dtype: pl.DataType) -> pl.DataFrame:
    """Return an empty DataFrame adhering strictly to SIGNAL_COLUMNS."""
    return pl.DataFrame(
        schema={
            "timestamp": ts_dtype,
            "symbol": pl.Utf8,
            "signal_type": pl.Utf8,
            "signal_strength": pl.Utf8,
            "close_price": pl.Float64,
            "pct_change": pl.Float64,
            "description": pl.Utf8,
        }
    )


def detect_signals(
    df: pl.DataFrame,
    latest_only: bool = False,
    hose_limit_pct: float = HOSE_LIMIT_THRESHOLD_PCT,
) -> pl.DataFrame:
    """Detect 7 standard TA signals plus HOSE ceiling/floor (±6.5%) alerts.

    Expects an indicator-enriched DataFrame containing:
    timestamp, symbol, close, pct_change, sma20, sma50, rsi14,
    bb_upper, bb_lower, volume_ratio.

    Args:
        df: Chronologically ordered Gold indicator DataFrame (1 or multiple symbols).
        latest_only: When True, emit signals only for the newest session of each symbol.
        hose_limit_pct: Threshold for HOSE near-ceiling / near-floor alert (default 6.5%).

    Returns:
        Polars DataFrame matching SIGNAL_COLUMNS, sorted by (timestamp, symbol, signal_type).
    """
    required = {
        "timestamp",
        "symbol",
        "close",
        "sma20",
        "sma50",
        "rsi14",
        "bb_upper",
        "bb_lower",
        "volume_ratio",
    }
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValueError(f"Thiếu cột chỉ số để phát hiện tín hiệu: {missing}")

    ts_dtype = df.schema["timestamp"]
    if df.is_empty():
        return _empty_signals_df(ts_dtype)

    working = df.sort(["symbol", "timestamp"])
    if "pct_change" not in working.columns:
        working = working.with_columns(
            pl.lit(None).cast(pl.Float64).alias("pct_change")
        )

    working = working.with_columns(
        [
            pl.col("sma20").shift(1).over("symbol").alias("_prev_sma20"),
            pl.col("sma50").shift(1).over("symbol").alias("_prev_sma50"),
        ]
    )

    if latest_only:
        working = working.group_by("symbol", maintain_order=True).tail(1)

    def _build_frame(
        filtered: pl.DataFrame,
        sig_type: SignalType,
        strength_expr: pl.Expr,
        desc_expr: pl.Expr,
    ) -> pl.DataFrame:
        return filtered.select(
            [
                pl.col("timestamp"),
                pl.col("symbol").cast(pl.Utf8),
                pl.lit(sig_type.value).cast(pl.Utf8).alias("signal_type"),
                strength_expr.cast(pl.Utf8).alias("signal_strength"),
                pl.col("close").cast(pl.Float64).alias("close_price"),
                pl.col("pct_change").cast(pl.Float64).alias("pct_change"),
                desc_expr.cast(pl.Utf8).alias("description"),
            ]
        )

    parts: list[pl.DataFrame] = []

    # 1. Golden Cross: SMA20 cắt lên trên SMA50
    golden = working.filter(
        pl.col("_prev_sma20").is_not_null()
        & pl.col("_prev_sma50").is_not_null()
        & pl.col("sma20").is_not_null()
        & pl.col("sma50").is_not_null()
        & (pl.col("_prev_sma20") <= pl.col("_prev_sma50"))
        & (pl.col("sma20") > pl.col("sma50"))
    )
    if not golden.is_empty():
        parts.append(
            _build_frame(
                golden,
                SignalType.GOLDEN_CROSS,
                pl.lit("HIGH"),
                pl.format(
                    "Golden Cross: SMA20 ({}) cắt lên SMA50 ({})",
                    pl.col("sma20").round(1),
                    pl.col("sma50").round(1),
                ),
            )
        )

    # 2. Death Cross: SMA20 cắt xuống dưới SMA50
    death = working.filter(
        pl.col("_prev_sma20").is_not_null()
        & pl.col("_prev_sma50").is_not_null()
        & pl.col("sma20").is_not_null()
        & pl.col("sma50").is_not_null()
        & (pl.col("_prev_sma20") >= pl.col("_prev_sma50"))
        & (pl.col("sma20") < pl.col("sma50"))
    )
    if not death.is_empty():
        parts.append(
            _build_frame(
                death,
                SignalType.DEATH_CROSS,
                pl.lit("HIGH"),
                pl.format(
                    "Death Cross: SMA20 ({}) cắt xuống SMA50 ({})",
                    pl.col("sma20").round(1),
                    pl.col("sma50").round(1),
                ),
            )
        )

    # 3. RSI Oversold (< 30)
    rsi_oversold = working.filter(
        pl.col("rsi14").is_not_null() & (pl.col("rsi14") < RSI_OVERSOLD_THRESHOLD)
    )
    if not rsi_oversold.is_empty():
        parts.append(
            _build_frame(
                rsi_oversold,
                SignalType.RSI_OVERSOLD,
                pl.lit("MEDIUM"),
                pl.format("RSI(14) vùng quá bán: {}", pl.col("rsi14").round(1)),
            )
        )

    # 4. RSI Overbought (> 70)
    rsi_overbought = working.filter(
        pl.col("rsi14").is_not_null() & (pl.col("rsi14") > RSI_OVERBOUGHT_THRESHOLD)
    )
    if not rsi_overbought.is_empty():
        parts.append(
            _build_frame(
                rsi_overbought,
                SignalType.RSI_OVERBOUGHT,
                pl.lit("MEDIUM"),
                pl.format("RSI(14) vùng quá mua: {}", pl.col("rsi14").round(1)),
            )
        )

    # 5. Volume Spike (volume_ratio > 2.0)
    vol_spike = working.filter(
        pl.col("volume_ratio").is_not_null()
        & (pl.col("volume_ratio") > VOLUME_SPIKE_THRESHOLD)
    )
    if not vol_spike.is_empty():
        strength_expr = (
            pl.when(
                pl.col("pct_change").is_not_null()
                & (pl.col("pct_change").abs() >= HIGH_STRENGTH_VOL_MOVE_PCT)
            )
            .then(pl.lit("HIGH"))
            .otherwise(pl.lit("MEDIUM"))
        )
        parts.append(
            _build_frame(
                vol_spike,
                SignalType.VOLUME_SPIKE,
                strength_expr,
                pl.format(
                    "Đột biến khối lượng: gấp {}x trung bình 20 phiên",
                    pl.col("volume_ratio").round(2),
                ),
            )
        )

    # 6. BB Breakout Upper (close > bb_upper)
    bb_upper = working.filter(
        pl.col("bb_upper").is_not_null() & (pl.col("close") > pl.col("bb_upper"))
    )
    if not bb_upper.is_empty():
        parts.append(
            _build_frame(
                bb_upper,
                SignalType.BB_BREAKOUT_UPPER,
                pl.lit("MEDIUM"),
                pl.format(
                    "Giá ({}) vượt dải trên Bollinger ({})",
                    pl.col("close").round(1),
                    pl.col("bb_upper").round(1),
                ),
            )
        )

    # 7. BB Breakout Lower (close < bb_lower)
    bb_lower = working.filter(
        pl.col("bb_lower").is_not_null() & (pl.col("close") < pl.col("bb_lower"))
    )
    if not bb_lower.is_empty():
        parts.append(
            _build_frame(
                bb_lower,
                SignalType.BB_BREAKOUT_LOWER,
                pl.lit("MEDIUM"),
                pl.format(
                    "Giá ({}) thủng dải dưới Bollinger ({})",
                    pl.col("close").round(1),
                    pl.col("bb_lower").round(1),
                ),
            )
        )

    # 8. HOSE Ceiling (tăng trần / cận trần >= +6.5%)
    hose_ceil = working.filter(
        pl.col("pct_change").is_not_null() & (pl.col("pct_change") >= hose_limit_pct)
    )
    if not hose_ceil.is_empty():
        parts.append(
            _build_frame(
                hose_ceil,
                SignalType.HOSE_CEILING,
                pl.lit("HIGH"),
                pl.format(
                    "Tăng trần/cận trần HOSE: +{}%",
                    pl.col("pct_change").round(2),
                ),
            )
        )

    # 9. HOSE Floor (giảm sàn / cận sàn <= -6.5%)
    hose_floor = working.filter(
        pl.col("pct_change").is_not_null() & (pl.col("pct_change") <= -hose_limit_pct)
    )
    if not hose_floor.is_empty():
        parts.append(
            _build_frame(
                hose_floor,
                SignalType.HOSE_FLOOR,
                pl.lit("HIGH"),
                pl.format(
                    "Giảm sàn/cận sàn HOSE: {}%",
                    pl.col("pct_change").round(2),
                ),
            )
        )

    if not parts:
        return _empty_signals_df(ts_dtype)

    return pl.concat(parts, how="vertical").sort(["timestamp", "symbol", "signal_type"])
