"""Volume-based technical indicators (Volume SMA 20, Volume Ratio) in pure Polars."""

import polars as pl


def calculate_volume_sma(volume: pl.Series, period: int = 20) -> pl.Series:
    """Calculate rolling Simple Moving Average of traded volume.

    Args:
        volume: Chronologically ordered trading volume series.
        period: Rolling window length (default 20).

    Returns:
        Polars Float64 Series of average volume.

    Raises:
        ValueError: If period <= 0.
    """
    if period <= 0:
        raise ValueError(f"period phải > 0, nhận được: {period}")

    return volume.cast(pl.Float64).rolling_mean(
        window_size=period,
        min_samples=period,
    )


def calculate_volume_ratio(volume: pl.Series, vol_sma: pl.Series) -> pl.Series:
    """Calculate volume / vol_sma safely (returns null when vol_sma is null or <= 0)."""
    ratio_df = pl.DataFrame(
        {
            "volume": volume.cast(pl.Float64),
            "vol_sma": vol_sma.cast(pl.Float64),
        }
    ).select(
        pl.when(pl.col("vol_sma").is_not_null() & (pl.col("vol_sma") > 0.0))
        .then(pl.col("volume") / pl.col("vol_sma"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("volume_ratio")
    )
    return ratio_df.get_column("volume_ratio")


def add_volume_indicators(df: pl.DataFrame) -> pl.DataFrame:
    """Attach vol_sma20 and volume_ratio columns to a single-symbol DataFrame."""
    volume = df.get_column("volume")
    vol_sma20 = calculate_volume_sma(volume, period=20).alias("vol_sma20")
    volume_ratio = calculate_volume_ratio(volume, vol_sma20).alias("volume_ratio")
    return df.with_columns([vol_sma20, volume_ratio])
