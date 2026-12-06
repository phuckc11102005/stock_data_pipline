"""Oscillator indicators (RSI 14, MACD 12/26/9, Bollinger Bands 20/2) in pure Polars."""

import polars as pl

from processing.indicators.moving_averages import calculate_ema


def _wilder_rma(values: pl.Series, period: int) -> pl.Series:
    """Compute Wilder's Running Moving Average (TradingView ta.rma, alpha = 1/period)."""
    series = values.cast(pl.Float64)
    n = series.len()
    if n == 0:
        return series

    non_null_indices = (
        pl.DataFrame({"idx": pl.arange(0, n, eager=True), "val": series})
        .filter(pl.col("val").is_not_null())
        .get_column("idx")
        .to_list()
    )
    if len(non_null_indices) < period:
        return pl.Series(name=series.name, values=[None] * n, dtype=pl.Float64)

    seed_idx = int(non_null_indices[period - 1])
    seed_positions = non_null_indices[:period]
    seed_mean = series.gather(seed_positions).mean()

    idx_series = pl.arange(0, n, eager=True)
    seeded = (
        pl.DataFrame({"idx": idx_series, "val": series})
        .select(
            pl.when(pl.col("idx") < seed_idx)
            .then(None)
            .when(pl.col("idx") == seed_idx)
            .then(pl.lit(seed_mean, dtype=pl.Float64))
            .otherwise(pl.col("val"))
            .cast(pl.Float64)
            .alias("seeded")
        )
        .get_column("seeded")
    )
    return seeded.ewm_mean(alpha=1.0 / period, adjust=False, ignore_nulls=True)


def calculate_rsi(close_prices: pl.Series, period: int = 14) -> pl.Series:
    """Calculate Relative Strength Index (RSI) using Wilder smoothing (TradingView ta.rsi).

    Args:
        close_prices: Chronologically ordered close prices.
        period: Lookback period (default 14).

    Returns:
        Polars Float64 Series in [0, 100], with nulls when fewer than period + 1 rows exist.

    Raises:
        ValueError: If period <= 0.
    """
    if period <= 0:
        raise ValueError(f"period phải > 0, nhận được: {period}")

    series = close_prices.cast(pl.Float64)
    n = series.len()
    if n < period + 1:
        return pl.Series(name="rsi14", values=[None] * n, dtype=pl.Float64)

    delta = series.diff()
    gains = delta.clip(lower_bound=0.0)
    losses = (-delta).clip(lower_bound=0.0)

    avg_gain = _wilder_rma(gains, period)
    avg_loss = _wilder_rma(losses, period)

    rsi_df = pl.DataFrame({"avg_gain": avg_gain, "avg_loss": avg_loss}).select(
        pl.when(pl.col("avg_gain").is_null() | pl.col("avg_loss").is_null())
        .then(None)
        .when((pl.col("avg_loss") == 0.0) & (pl.col("avg_gain") == 0.0))
        .then(50.0)
        .when(pl.col("avg_loss") == 0.0)
        .then(100.0)
        .otherwise(100.0 - (100.0 / (1.0 + (pl.col("avg_gain") / pl.col("avg_loss")))))
        .cast(pl.Float64)
        .alias(f"rsi{period}")
    )
    return rsi_df.get_column(f"rsi{period}")


def calculate_macd(
    close_prices: pl.Series,
    fast_period: int = 12,
    slow_period: int = 26,
    signal_period: int = 9,
) -> pl.DataFrame:
    """Calculate MACD line, signal line, and histogram matching TradingView ta.macd.

    Args:
        close_prices: Chronologically ordered close prices.
        fast_period: Fast EMA span (default 12).
        slow_period: Slow EMA span (default 26).
        signal_period: Signal EMA span on MACD line (default 9).

    Returns:
        Polars DataFrame with columns: macd, macd_signal, macd_hist.

    Raises:
        ValueError: If periods are invalid or fast_period >= slow_period.
    """
    if fast_period <= 0 or slow_period <= 0 or signal_period <= 0:
        raise ValueError("Các tham số period của MACD phải > 0.")
    if fast_period >= slow_period:
        raise ValueError("fast_period phải nhỏ hơn slow_period.")

    ema_fast = calculate_ema(close_prices, fast_period)
    ema_slow = calculate_ema(close_prices, slow_period)
    macd_line = (ema_fast - ema_slow).alias("macd")
    signal_line = calculate_ema(macd_line, signal_period).alias("macd_signal")
    hist_line = (macd_line - signal_line).alias("macd_hist")

    return pl.DataFrame(
        {
            "macd": macd_line,
            "macd_signal": signal_line,
            "macd_hist": hist_line,
        }
    )


def calculate_bollinger_bands(
    close_prices: pl.Series,
    period: int = 20,
    num_std: float = 2.0,
) -> pl.DataFrame:
    """Calculate Bollinger Bands (middle, upper, lower) matching TradingView ta.bb.

    Uses population standard deviation (ddof=0) to match TradingView's ta.stdev.

    Args:
        close_prices: Chronologically ordered close prices.
        period: Rolling window size (default 20).
        num_std: Standard deviation multiplier (default 2.0).

    Returns:
        Polars DataFrame with columns: bb_upper, bb_middle, bb_lower.

    Raises:
        ValueError: If period <= 0 or num_std <= 0.
    """
    if period <= 0:
        raise ValueError(f"period phải > 0, nhận được: {period}")
    if num_std <= 0:
        raise ValueError(f"num_std phải > 0, nhận được: {num_std}")

    series = close_prices.cast(pl.Float64)
    middle = series.rolling_mean(window_size=period, min_samples=period)
    std = series.rolling_std(window_size=period, min_samples=period, ddof=0)

    return pl.DataFrame(
        {
            "bb_upper": (middle + num_std * std).alias("bb_upper"),
            "bb_middle": middle.alias("bb_middle"),
            "bb_lower": (middle - num_std * std).alias("bb_lower"),
        }
    )


def add_oscillators(df: pl.DataFrame) -> pl.DataFrame:
    """Attach RSI 14, MACD (12, 26, 9), and Bollinger Bands (20, 2) to a DataFrame."""
    close = df.get_column("close")
    rsi = calculate_rsi(close, period=14).alias("rsi14")
    macd_df = calculate_macd(close, fast_period=12, slow_period=26, signal_period=9)
    bb_df = calculate_bollinger_bands(close, period=20, num_std=2.0)

    return df.with_columns(
        [
            rsi,
            macd_df.get_column("macd"),
            macd_df.get_column("macd_signal"),
            macd_df.get_column("macd_hist"),
            bb_df.get_column("bb_upper"),
            bb_df.get_column("bb_middle"),
            bb_df.get_column("bb_lower"),
        ]
    )
