"""HOSE symbols and market configuration loader with Pydantic validation."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

DEFAULT_SYMBOLS_PATH = Path(__file__).resolve().parent / "symbols.yaml"

AllowedInterval = Literal["1m", "5m", "15m", "1h", "1d", "1w"]
AllowedSource = Literal["vnstock", "yfinance"]


class ScheduleConfig(BaseModel):
    """Cron schedule configuration in local Vietnam timezone."""

    eod_ingest_cron: str = Field(
        default="30 15 * * 1-5",
        description="Cron schedule for end-of-day HOSE ingestion.",
    )
    morning_briefing_cron: str = Field(
        default="0 9 * * 1-5",
        description="Cron schedule for 09:00 AM ICT previous-session briefing.",
    )


class MarketConfig(BaseModel):
    """Market-wide settings for the Vietnamese stock market (HOSE)."""

    exchange: str = Field(default="HOSE", min_length=1)
    country: str = Field(default="VN", min_length=2, max_length=5)
    currency: str = Field(default="VND", min_length=3, max_length=5)
    timezone: str = Field(default="Asia/Ho_Chi_Minh", min_length=1)
    interval: AllowedInterval = Field(default="1d")
    price_limit_pct: float = Field(default=7.0, gt=0.0, le=100.0)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)


class RealtimeThresholdsConfig(BaseModel):
    """Anomaly detection thresholds for Near Real-Time Intraday HOSE monitoring."""

    big_trade_value_vnd: float = Field(default=1_000_000_000.0, gt=0.0)
    intraday_vol_spike_ratio: float = Field(default=3.0, gt=1.0)
    rapid_price_move_pct: float = Field(default=2.0, gt=0.0)
    near_limit_pct: float = Field(default=5.5, gt=0.0, le=10.0)


class RealtimeHoseConfig(BaseModel):
    """Polling schedule, cooldown, and thresholds for HOSE intraday monitoring."""

    poll_interval_seconds: int = Field(default=60, ge=10)
    trading_sessions_ict: list[tuple[str, str]] = Field(
        default_factory=lambda: [("09:00", "11:30"), ("13:00", "14:45")]
    )
    cooldown_minutes: int = Field(default=15, ge=1)
    thresholds: RealtimeThresholdsConfig = Field(
        default_factory=RealtimeThresholdsConfig
    )


class SymbolEntry(BaseModel):
    """Base symbol configuration shared by market indices and equities."""

    symbol: str = Field(min_length=1)
    name: str = Field(min_length=1)
    source: AllowedSource = Field(default="vnstock")

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        """Strip whitespace and convert symbol to uppercase."""
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("symbol không được để trống")
        return cleaned


class IndexSymbol(SymbolEntry):
    """Market index entry (e.g. VNINDEX, VN30)."""


class EquitySymbol(SymbolEntry):
    """Individual stock ticker entry on HOSE or configured exchange."""

    sector: str = Field(default="Khác")
    exchange: str = Field(default="HOSE", min_length=1)

    @field_validator("exchange")
    @classmethod
    def normalize_exchange(cls, value: str) -> str:
        """Strip whitespace and convert exchange code to uppercase."""
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("exchange không được để trống")
        return cleaned


class SymbolsConfig(BaseModel):
    """Top-level validated configuration loaded from config/symbols.yaml."""

    market: MarketConfig = Field(default_factory=MarketConfig)
    indices: list[IndexSymbol] = Field(default_factory=list)
    watchlist: list[EquitySymbol] = Field(min_length=1)
    realtime_hose: RealtimeHoseConfig = Field(default_factory=RealtimeHoseConfig)

    @model_validator(mode="after")
    def ensure_unique_symbols(self) -> "SymbolsConfig":
        """Ensure no duplicate symbols exist across indices and watchlist."""
        entries: list[SymbolEntry] = [*self.indices, *self.watchlist]
        seen: set[str] = set()
        for item in entries:
            if item.symbol in seen:
                raise ValueError(f"Mã chứng khoán bị trùng lặp: {item.symbol}")
            seen.add(item.symbol)
        return self

    @property
    def index_symbols(self) -> list[str]:
        """Return list of configured market index codes."""
        return [item.symbol for item in self.indices]

    @property
    def equity_symbols(self) -> list[str]:
        """Return list of configured equity tickers."""
        return [item.symbol for item in self.watchlist]

    @property
    def all_symbols(self) -> list[str]:
        """Return all configured symbols (indices followed by equities)."""
        return self.index_symbols + self.equity_symbols

    def is_index(self, symbol: str) -> bool:
        """Check whether a symbol is configured as a market index."""
        return symbol.strip().upper() in set(self.index_symbols)

    def get_symbols_by_source(self, source: AllowedSource) -> list[str]:
        """Return all symbols configured to be fetched from a given source."""
        entries: list[SymbolEntry] = [*self.indices, *self.watchlist]
        return [item.symbol for item in entries if item.source == source]


def load_symbols_config(
    config_path: Path | str | None = None,
) -> SymbolsConfig:
    """Load and validate symbols configuration from a YAML file.

    Args:
        config_path: Optional path to a YAML file. Defaults to config/symbols.yaml.

    Returns:
        Validated SymbolsConfig object.

    Raises:
        FileNotFoundError: If the YAML file does not exist.
        ValueError: If the YAML content is empty or not a mapping.
    """
    path = Path(config_path) if config_path is not None else DEFAULT_SYMBOLS_PATH
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy file cấu hình symbols: {path}")

    with path.open("r", encoding="utf-8") as file:
        raw_data = yaml.safe_load(file)

    if not isinstance(raw_data, dict):
        raise ValueError(f"File YAML không hợp lệ (cần mapping ở cấp gốc): {path}")

    return SymbolsConfig.model_validate(raw_data)
