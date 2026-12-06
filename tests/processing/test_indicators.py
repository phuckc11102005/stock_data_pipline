"""Unit tests for processing/indicators/ (SMA, EMA, RSI, MACD, BB, Volume)."""

import math

import polars as pl
import pytest

from processing.indicators.moving_averages import (
    add_moving_averages,
    calculate_ema,
    calculate_sma,
)
from processing.indicators.oscillators import (
    add_oscillators,
    calculate_bollinger_bands,
    calculate_macd,
    calculate_rsi,
)
from processing.indicators.volume import (
    add_volume_indicators,
    calculate_volume_ratio,
    calculate_volume_sma,
)


def _reference_ema(values: list[float], period: int) -> list[float | None]:
    """Reference TradingView SMA-seeded EMA computed in plain Python."""
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result
    alpha = 2.0 / (period + 1.0)
    ema = sum(values[:period]) / period
    result[period - 1] = ema
    for idx in range(period, len(values)):
        ema = alpha * values[idx] + (1.0 - alpha) * ema
        result[idx] = ema
    return result


def _reference_wilder_rsi(values: list[float], period: int = 14) -> list[float | None]:
    """Reference TradingView Wilder-smoothed RSI computed in plain Python."""
    n = len(values)
    result: list[float | None] = [None] * n
    if n < period + 1:
        return result
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, n)]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, n)]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def _to_rsi(ag: float, al: float) -> float:
        if al == 0.0 and ag == 0.0:
            return 50.0
        if al == 0.0:
            return 100.0
        return 100.0 - (100.0 / (1.0 + ag / al))

    result[period] = _to_rsi(avg_gain, avg_loss)
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        result[i + 1] = _to_rsi(avg_gain, avg_loss)
    return result


def test_sma20_matches_known_values() -> None:
    """SMA20 matches exact manual arithmetic mean with nulls for first 19 rows."""
    prices = pl.Series("close", [float(x) for x in range(10, 35)])  # 25 values: 10..34
    result = calculate_sma(prices, period=20)

    assert result[:19].is_null().all()
    # Mean of 10..29 is 19.5; mean of 15..34 is 24.5
    assert result[19] == pytest.approx(19.5, rel=1e-6)
    assert result[-1] == pytest.approx(24.5, rel=1e-6)


def test_ema_matches_tradingview_formula() -> None:
    """EMA matches TradingView SMA-seeded EMA within < 0.01% error."""
    values = [
        44.34,
        44.09,
        44.15,
        43.61,
        44.33,
        44.83,
        45.10,
        45.42,
        45.84,
        46.08,
        45.89,
        46.03,
        45.61,
        46.28,
        46.28,
        46.00,
        46.03,
        46.41,
        46.22,
        45.64,
        46.21,
        46.25,
        45.71,
        46.45,
        45.78,
        45.35,
        44.03,
        44.18,
        44.22,
        44.57,
    ]
    expected = _reference_ema(values, period=12)
    actual = calculate_ema(pl.Series("close", values), period=12)

    assert actual[:11].is_null().all()
    for idx in range(11, len(values)):
        assert actual[idx] == pytest.approx(expected[idx], rel=1e-6)

    # Insufficient data returns all nulls
    short = calculate_ema(pl.Series("close", [10.0, 11.0, 12.0]), period=12)
    assert short.is_null().all()


def test_rsi_returns_nan_for_insufficient_data() -> None:
    """RSI returns all nulls when fewer than period + 1 observations are available."""
    short_prices = pl.Series("close", [float(i) for i in range(1, 15)])  # 14 values
    result = calculate_rsi(short_prices, period=14)
    assert result.len() == 14
    assert result.is_null().all()


def test_rsi_matches_tradingview_wilder_formula() -> None:
    """RSI 14 matches TradingView Wilder RMA within < 0.01% error, plus boundary cases."""
    # Classic Wilder 1978 RSI reference series
    values = [
        44.34,
        44.09,
        44.15,
        43.61,
        44.33,
        44.83,
        45.10,
        45.42,
        45.84,
        46.08,
        45.89,
        46.03,
        45.61,
        46.28,
        46.28,
        46.00,
        46.03,
        46.41,
        46.22,
        45.64,
        46.21,
        46.25,
        45.71,
        46.45,
        45.78,
        45.35,
        44.03,
        44.18,
        44.22,
        44.57,
    ]
    expected = _reference_wilder_rsi(values, period=14)
    actual = calculate_rsi(pl.Series("close", values), period=14)

    assert actual[:14].is_null().all()
    for idx in range(14, len(values)):
        assert actual[idx] == pytest.approx(expected[idx], rel=1e-4)

    # Monotonically rising prices -> RSI == 100.0
    rising = pl.Series("close", [float(100 + i) for i in range(20)])
    assert calculate_rsi(rising, period=14)[-1] == pytest.approx(100.0, abs=1e-6)

    # Completely flat prices -> RSI == 50.0
    flat = pl.Series("close", [50_000.0] * 20)
    assert calculate_rsi(flat, period=14)[-1] == pytest.approx(50.0, abs=1e-6)


def test_macd_and_bollinger_bands_match_tradingview() -> None:
    """MACD (12, 26, 9) and Bollinger Bands (20, 2 sigma ddof=0) match exact formulas."""
    values = [90_000.0 + math.sin(i / 4.0) * 3_500.0 + i * 120.0 for i in range(50)]
    series = pl.Series("close", values)

    macd_df = calculate_macd(series)
    ema12_ref = _reference_ema(values, 12)
    ema26_ref = _reference_ema(values, 26)
    assert macd_df.get_column("macd")[:25].is_null().all()
    assert macd_df.get_column("macd_signal")[:33].is_null().all()
    assert macd_df.get_column("macd")[-1] == pytest.approx(
        (ema12_ref[-1] or 0.0) - (ema26_ref[-1] or 0.0),
        rel=1e-6,
    )
    assert macd_df.get_column("macd_hist")[-1] == pytest.approx(
        macd_df.get_column("macd")[-1] - macd_df.get_column("macd_signal")[-1],
        rel=1e-6,
    )

    bb_df = calculate_bollinger_bands(series, period=20, num_std=2.0)
    last_window = values[-20:]
    mean_20 = sum(last_window) / 20.0
    pop_std_20 = math.sqrt(sum((x - mean_20) ** 2 for x in last_window) / 20.0)
    assert bb_df.get_column("bb_middle")[-1] == pytest.approx(mean_20, rel=1e-6)
    assert bb_df.get_column("bb_upper")[-1] == pytest.approx(
        mean_20 + 2.0 * pop_std_20, rel=1e-6
    )
    assert bb_df.get_column("bb_lower")[-1] == pytest.approx(
        mean_20 - 2.0 * pop_std_20, rel=1e-6
    )


def test_volume_indicators_and_dataframe_helpers() -> None:
    """Volume SMA 20 & ratio handle zero volume safely; add_* helpers attach all columns."""
    vols = [1_000_000] * 19 + [2_000_000, 3_000_000]
    vol_series = pl.Series("volume", vols)
    vol_sma = calculate_volume_sma(vol_series, period=20)
    vol_ratio = calculate_volume_ratio(vol_series, vol_sma)

    assert vol_sma[:19].is_null().all()
    assert vol_sma[19] == pytest.approx(1_050_000.0, rel=1e-6)
    assert vol_ratio[19] == pytest.approx(2_000_000.0 / 1_050_000.0, rel=1e-6)

    # Zero average volume yields null ratio instead of ZeroDivisionError/Inf
    zero_ratio = calculate_volume_ratio(
        pl.Series("volume", [0, 100]),
        pl.Series("vol_sma", [0.0, 0.0]),
    )
    assert zero_ratio.is_null().all()

    df = pl.DataFrame(
        {
            "close": [90_000.0 + i * 200.0 for i in range(60)],
            "volume": [1_000_000 + i * 10_000 for i in range(60)],
        }
    )
    enriched = add_volume_indicators(add_oscillators(add_moving_averages(df)))
    expected_cols = {
        "sma20",
        "sma50",
        "sma200",
        "ema12",
        "ema26",
        "rsi14",
        "macd",
        "macd_signal",
        "macd_hist",
        "bb_upper",
        "bb_middle",
        "bb_lower",
        "vol_sma20",
        "volume_ratio",
    }
    assert expected_cols.issubset(set(enriched.columns))


def test_invalid_indicator_parameters_raise_value_error() -> None:
    """Invalid periods or multipliers raise descriptive ValueError."""
    s = pl.Series("close", [10.0, 11.0, 12.0])
    with pytest.raises(ValueError):
        calculate_sma(s, period=0)
    with pytest.raises(ValueError):
        calculate_ema(s, period=-1)
    with pytest.raises(ValueError):
        calculate_rsi(s, period=0)
    with pytest.raises(ValueError):
        calculate_macd(s, fast_period=26, slow_period=12)
    with pytest.raises(ValueError):
        calculate_macd(s, fast_period=0, slow_period=26)
    with pytest.raises(ValueError):
        calculate_bollinger_bands(s, period=0)
    with pytest.raises(ValueError):
        calculate_bollinger_bands(s, period=20, num_std=0.0)
    with pytest.raises(ValueError):
        calculate_volume_sma(pl.Series("volume", [100]), period=0)
