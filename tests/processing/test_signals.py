"""Unit tests for processing/signals/detector.py (7 TA signals + HOSE limits)."""

from datetime import datetime

import polars as pl
import pytest

from processing.signals.detector import SIGNAL_COLUMNS, SignalType, detect_signals


def _base_indicator_rows(
    overrides: list[dict[str, object]],
    symbol: str = "FPT",
) -> pl.DataFrame:
    """Create a synthetic Gold indicator DataFrame for deterministic signal testing."""
    rows: list[dict[str, object]] = []
    for idx, ov in enumerate(overrides):
        row: dict[str, object] = {
            "timestamp": datetime(2026, 10, idx + 1, 15, 0),
            "symbol": symbol,
            "close": 95_000.0,
            "pct_change": 0.5,
            "sma20": 94_000.0,
            "sma50": 95_000.0,
            "rsi14": 50.0,
            "bb_upper": 100_000.0,
            "bb_lower": 90_000.0,
            "volume_ratio": 1.0,
        }
        row.update(ov)
        rows.append(row)
    return pl.DataFrame(rows)


def test_golden_cross_detected_correctly() -> None:
    """Golden Cross fires with HIGH strength when SMA20 crosses above SMA50."""
    df = _base_indicator_rows(
        [
            {"sma20": 94_500.0, "sma50": 95_000.0},
            {"sma20": 95_200.0, "sma50": 95_000.0},
        ]
    )
    signals = detect_signals(df)

    assert tuple(signals.columns) == SIGNAL_COLUMNS
    assert signals.height == 1
    assert signals.get_column("signal_type").to_list() == [SignalType.GOLDEN_CROSS]
    assert signals.get_column("signal_strength").to_list() == ["HIGH"]


def test_death_cross_detected() -> None:
    """Death Cross fires with HIGH strength when SMA20 crosses below SMA50."""
    df = _base_indicator_rows(
        [
            {"sma20": 95_500.0, "sma50": 95_000.0},
            {"sma20": 94_800.0, "sma50": 95_000.0},
        ]
    )
    signals = detect_signals(df)

    assert signals.height == 1
    assert signals.get_column("signal_type").to_list() == [SignalType.DEATH_CROSS]
    assert signals.get_column("signal_strength").to_list() == ["HIGH"]


def test_volume_spike_detected() -> None:
    """Volume spike fires MEDIUM normally and HIGH when accompanied by >=3% price move."""
    df = _base_indicator_rows(
        [
            {"volume_ratio": 2.3, "pct_change": 1.2},
            {"volume_ratio": 3.1, "pct_change": 4.5},
        ]
    )
    signals = detect_signals(df)

    assert signals.get_column("signal_type").to_list() == [
        SignalType.VOLUME_SPIKE,
        SignalType.VOLUME_SPIKE,
    ]
    assert signals.get_column("signal_strength").to_list() == ["MEDIUM", "HIGH"]


def test_rsi_bollinger_and_hose_ceiling_floor_detected() -> None:
    """RSI extremes, Bollinger breakouts, and HOSE ±6.5% ceiling/floor alerts all fire."""
    df = _base_indicator_rows(
        [
            {
                "close": 102_000.0,
                "pct_change": 6.85,
                "rsi14": 74.5,
                "bb_upper": 100_000.0,
            },
            {
                "close": 88_000.0,
                "pct_change": -6.92,
                "rsi14": 25.0,
                "bb_lower": 90_000.0,
            },
        ]
    )
    signals = detect_signals(df)
    found = dict(
        zip(
            signals.get_column("signal_type").to_list(),
            signals.get_column("signal_strength").to_list(),
            strict=True,
        )
    )

    assert found[SignalType.RSI_OVERBOUGHT] == "MEDIUM"
    assert found[SignalType.RSI_OVERSOLD] == "MEDIUM"
    assert found[SignalType.BB_BREAKOUT_UPPER] == "MEDIUM"
    assert found[SignalType.BB_BREAKOUT_LOWER] == "MEDIUM"
    assert found[SignalType.HOSE_CEILING] == "HIGH"
    assert found[SignalType.HOSE_FLOOR] == "HIGH"


def test_detect_signals_latest_only_and_edge_cases() -> None:
    """latest_only restricts signals to newest row; empty/missing columns handled cleanly."""
    df = _base_indicator_rows(
        [
            {"rsi14": 25.0},  # older session oversold
            {"rsi14": 55.0},  # newest session neutral
        ]
    )
    assert detect_signals(df, latest_only=False).height == 1
    assert detect_signals(df, latest_only=True).height == 0
    assert detect_signals(df.head(0)).height == 0

    with pytest.raises(ValueError, match="Thiếu cột chỉ số"):
        detect_signals(df.drop("rsi14"))
