"""Moving average indicators (SMA 20/50/200, EMA 12/26) in pure Polars."""

import polars as pl


def calculate_sma(close_prices: pl.Series, period: int) -> pl.Series:
    """Calculate Simple Moving Average (SMA) matching TradingView ta.sma.

    Args:
        close_prices: Chronologically ordered close price series.
        period: Rolling window length (must be > 0).

    Returns:
        Polars Float64 Series with nulls for initial rows lacking enough samples.

    Raises:
        ValueError: If period <= 0.
    """
    if period <= 0:
        raise ValueError(f"period phải > 0, nhận được: {period}")

    return close_prices.cast(pl.Float64).rolling_mean(
        window_size=period,
        min_samples=period,
    )


def calculate_ema(close_prices: pl.Series, period: int) -> pl.Series:
    """Calculate Exponential Moving Average (EMA) seeded with SMA to match TradingView ta.ema.

    Leading nulls in the input series (e.g. when computing MACD signal on MACD) are
    preserved; the EMA initializes at the `period`-th valid observation using the simple
    mean of the first `period` valid observations, then applies alpha = 2 / (period + 1).

    Args:
        close_prices: Chronologically ordered price or indicator series.
        period: EMA span length (must be > 0).

    Returns:
        Polars Float64 Series matching TradingView EMA values.

    Raises:
        ValueError: If period <= 0.
    """
    if period <= 0:
        raise ValueError(f"period phải > 0, nhận được: {period}")

    series = close_prices.cast(pl.Float64)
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

    alpha = 2.0 / (period + 1.0)
    result = seeded.ewm_mean(alpha=alpha, adjust=False, ignore_nulls=True)
    return result.alias(series.name)


def add_moving_averages(df: pl.DataFrame) -> pl.DataFrame:
    """Attach SMA 20/50/200 and EMA 12/26 columns to a single-symbol OHLCV DataFrame.

    Args:
        df: Chronologically sorted Polars DataFrame containing a 'close' column.

    Returns:
        DataFrame with columns sma20, sma50, sma200, ema12, ema26 added.
    """
    close = df.get_column("close")
    return df.with_columns(
        [
            calculate_sma(close, 20).alias("sma20"),
            calculate_sma(close, 50).alias("sma50"),
            calculate_sma(close, 200).alias("sma200"),
            calculate_ema(close, 12).alias("ema12"),
            calculate_ema(close, 26).alias("ema26"),
        ]
    )
