"""Trading signal detection package for HOSE stocks."""

from processing.signals.detector import (
    HOSE_LIMIT_THRESHOLD_PCT,
    SIGNAL_COLUMNS,
    SignalType,
    detect_signals,
)

__all__ = [
    "HOSE_LIMIT_THRESHOLD_PCT",
    "SIGNAL_COLUMNS",
    "SignalType",
    "detect_signals",
]
