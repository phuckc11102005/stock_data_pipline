"""Unit tests for realtime/anomaly_detector.py (4 HOSE live anomaly detectors)."""

from datetime import datetime

import polars as pl

from config.symbols import RealtimeThresholdsConfig
from realtime.anomaly_detector import (
    IntradayAlertType,
    detect_intraday_anomalies,
    format_intraday_telegram_message,
)


def test_detects_all_four_hose_intraday_anomalies() -> None:
    """Whale trade, 5m volume spike, rapid 5m price jump, and near-ceiling all fire."""
    ticks = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 23, 9, 16, 0),
                datetime(2026, 10, 23, 9, 21, 0),
                datetime(2026, 10, 23, 9, 26, 0),
                datetime(2026, 10, 23, 9, 30, 10),
                datetime(2026, 10, 23, 9, 31, 0),
            ],
            "price": [100_000.0, 100_500.0, 101_000.0, 102_000.0, 106_000.0],
            "volume": [1_000, 1_000, 1_000, 2_000, 15_000],  # last tick = 1.59B VND!
            "match_type": ["Buy", "Buy", "Buy", "Buy", "Buy"],
            "symbol": ["FPT"] * 5,
        }
    )

    alerts = detect_intraday_anomalies(
        ticks_df=ticks,
        symbol="FPT",
        reference_price=100_000.0,  # +6.0% >= 5.5% near ceiling
        thresholds=RealtimeThresholdsConfig(),
    )

    detected_types = {a.alert_type for a in alerts}
    assert detected_types == {
        IntradayAlertType.WHALE_TRADE,
        IntradayAlertType.INTRADAY_VOL_SPIKE,
        IntradayAlertType.RAPID_PRICE_MOVE,
        IntradayAlertType.NEAR_CEILING_FLOOR,
    }

    for alert in alerts:
        tg_msg = format_intraday_telegram_message(alert)
        assert "FPT" in tg_msg
        assert "LIVE HOSE" in tg_msg
        assert "ICT" in tg_msg


def test_detects_near_floor_and_ignores_normal_ticks() -> None:
    """Near-floor (-6.0%) fires HIGH alert; calm ticks emit zero alerts."""
    calm_ticks = pl.DataFrame(
        {
            "timestamp": [
                datetime(2026, 10, 23, 9, 16, 0),
                datetime(2026, 10, 23, 9, 21, 0),
                datetime(2026, 10, 23, 9, 26, 0),
            ],
            "price": [90_000.0, 90_100.0, 90_200.0],
            "volume": [1_000, 1_100, 1_050],
            "match_type": ["Buy", "Sell", "Buy"],
            "symbol": ["VCB"] * 3,
        }
    )
    assert detect_intraday_anomalies(calm_ticks, "VCB", reference_price=90_000.0) == []
    assert detect_intraday_anomalies(calm_ticks.head(0), "VCB") == []

    floor_ticks = pl.DataFrame(
        {
            "timestamp": [datetime(2026, 10, 23, 10, 0, 0)],
            "price": [94_000.0],
            "volume": [500],
            "match_type": ["Sell"],
            "symbol": ["SSI"],
        }
    )
    floor_alerts = detect_intraday_anomalies(
        floor_ticks,
        symbol="SSI",
        reference_price=100_000.0,
    )
    assert len(floor_alerts) == 1
    assert floor_alerts[0].alert_type == IntradayAlertType.NEAR_CEILING_FLOOR
    assert "SÀN" in floor_alerts[0].message
