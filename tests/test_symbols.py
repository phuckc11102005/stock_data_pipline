"""Unit tests for HOSE symbols YAML configuration and Pydantic loader."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from config.symbols import SymbolsConfig, load_symbols_config


def test_load_default_hose_symbols_config() -> None:
    """Default config/symbols.yaml loads cleanly with HOSE market settings."""
    cfg = load_symbols_config()

    assert isinstance(cfg, SymbolsConfig)
    assert cfg.market.exchange == "HOSE"
    assert cfg.market.country == "VN"
    assert cfg.market.currency == "VND"
    assert cfg.market.timezone == "Asia/Ho_Chi_Minh"
    assert cfg.market.interval == "1d"
    assert cfg.market.price_limit_pct == 7.0
    assert cfg.market.schedule.eod_ingest_cron == "30 15 * * 1-5"
    assert cfg.market.schedule.morning_briefing_cron == "0 9 * * 1-5"

    assert cfg.index_symbols == ["VNINDEX", "VN30"]
    assert len(cfg.equity_symbols) == 10
    assert {
        "VCB",
        "FPT",
        "HPG",
        "VNM",
        "VIC",
        "VHM",
        "MBB",
        "TCB",
        "SSI",
        "MWG",
    } == set(cfg.equity_symbols)
    assert cfg.all_symbols == cfg.index_symbols + cfg.equity_symbols
    assert cfg.is_index("vnindex") is True
    assert cfg.is_index("VCB") is False
    assert len(cfg.get_symbols_by_source("vnstock")) == 12
    assert cfg.get_symbols_by_source("yfinance") == []


def test_load_symbols_normalizes_case_and_whitespace(tmp_path: Path) -> None:
    """Symbol codes and exchanges are trimmed and uppercased."""
    yaml_file = tmp_path / "symbols.yaml"
    yaml_file.write_text(
        """
market:
  exchange: HOSE
  timezone: Asia/Ho_Chi_Minh
  interval: 1d
  price_limit_pct: 7.0
indices:
  - symbol: " vnindex "
    name: VN-Index
    source: vnstock
watchlist:
  - symbol: " fpt "
    name: FPT Corp
    exchange: " hose "
    source: vnstock
""".strip(),
        encoding="utf-8",
    )

    cfg = load_symbols_config(yaml_file)
    assert cfg.index_symbols == ["VNINDEX"]
    assert cfg.equity_symbols == ["FPT"]
    assert cfg.watchlist[0].exchange == "HOSE"


def test_load_symbols_rejects_duplicate_symbols(tmp_path: Path) -> None:
    """Duplicate symbols across indices or watchlist raise ValidationError."""
    yaml_file = tmp_path / "dup.yaml"
    yaml_file.write_text(
        """
indices:
  - symbol: VN30
    name: VN30-Index
watchlist:
  - symbol: VN30
    name: Duplicate Ticker
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="trùng lặp"):
        load_symbols_config(yaml_file)


def test_load_symbols_rejects_empty_watchlist(tmp_path: Path) -> None:
    """An empty watchlist raises ValidationError."""
    yaml_file = tmp_path / "empty_watchlist.yaml"
    yaml_file.write_text("watchlist: []\n", encoding="utf-8")

    with pytest.raises(ValidationError):
        load_symbols_config(yaml_file)


def test_load_symbols_rejects_blank_symbol(tmp_path: Path) -> None:
    """Whitespace-only symbol or exchange raises ValidationError."""
    yaml_file = tmp_path / "blank.yaml"
    yaml_file.write_text(
        """
indices:
  - symbol: "   "
    name: Blank Index
watchlist:
  - symbol: VCB
    name: Vietcombank
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_symbols_config(yaml_file)

    yaml_file_eq = tmp_path / "blank_eq.yaml"
    yaml_file_eq.write_text(
        """
watchlist:
  - symbol: "   "
    name: Blank Equity
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_symbols_config(yaml_file_eq)

    yaml_file_ex = tmp_path / "blank_ex.yaml"
    yaml_file_ex.write_text(
        """
watchlist:
  - symbol: VCB
    name: Vietcombank
    exchange: "   "
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_symbols_config(yaml_file_ex)


def test_load_symbols_missing_file(tmp_path: Path) -> None:
    """Missing YAML file raises FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        load_symbols_config(tmp_path / "nonexistent.yaml")


def test_load_symbols_invalid_root_type(tmp_path: Path) -> None:
    """Non-mapping YAML root raises ValueError."""
    yaml_file = tmp_path / "invalid_root.yaml"
    yaml_file.write_text("- VCB\n- FPT\n", encoding="utf-8")

    with pytest.raises(ValueError, match="mapping"):
        load_symbols_config(yaml_file)
