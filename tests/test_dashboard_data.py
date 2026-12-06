"""Unit tests for dashboard/data_loader.py Gold Layer queries and % return normalization."""

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from dashboard.data_loader import (
    load_available_symbols,
    load_indicator_history,
    load_intraday_alerts,
    load_market_summary,
    load_multi_symbol_returns,
    load_recent_signals,
)


def _seed_dashboard_db() -> Engine:
    """Create in-memory SQLite DB seeded with multi-symbol HOSE Gold data."""
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("""
                CREATE TABLE stock_indicators (
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    open REAL, high REAL, low REAL, close REAL NOT NULL,
                    prev_close REAL, pct_change REAL, volume INTEGER,
                    sma20 REAL, sma50 REAL, sma200 REAL,
                    ema12 REAL, ema26 REAL, rsi14 REAL,
                    macd REAL, macd_signal REAL, macd_hist REAL,
                    bb_upper REAL, bb_middle REAL, bb_lower REAL,
                    vol_sma20 REAL, volume_ratio REAL,
                    UNIQUE (symbol, timestamp)
                )
                """))
        conn.execute(text("""
                CREATE TABLE stock_signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    signal_strength TEXT NOT NULL,
                    close_price REAL, pct_change REAL, description TEXT
                )
                """))
        rows = [
            (
                "2026-10-22 15:00:00+0700",
                "VNINDEX",
                1270.0,
                1275.0,
                1265.0,
                1275.0,
                None,
                None,
                700_000_000,
                55.0,
                1.0,
            ),
            (
                "2026-10-23 15:00:00+0700",
                "VNINDEX",
                1275.0,
                1290.0,
                1274.0,
                1287.75,
                1275.0,
                1.0,
                800_000_000,
                58.0,
                1.2,
            ),
            (
                "2026-10-22 15:00:00+0700",
                "FPT",
                100_000.0,
                101_000.0,
                99_000.0,
                100_000.0,
                None,
                None,
                1_500_000,
                60.0,
                1.1,
            ),
            (
                "2026-10-23 15:00:00+0700",
                "FPT",
                100_500.0,
                107_000.0,
                100_000.0,
                107_000.0,
                100_000.0,
                7.0,
                3_500_000,
                72.0,
                2.5,
            ),
            (
                "2026-10-22 15:00:00+0700",
                "VCB",
                90_000.0,
                91_000.0,
                89_500.0,
                90_000.0,
                None,
                None,
                1_200_000,
                48.0,
                0.9,
            ),
            (
                "2026-10-23 15:00:00+0700",
                "VCB",
                90_000.0,
                92_000.0,
                89_800.0,
                91_800.0,
                90_000.0,
                2.0,
                1_400_000,
                52.0,
                1.1,
            ),
            (
                "2026-10-22 15:00:00+0700",
                "HPG",
                28_000.0,
                28_500.0,
                27_800.0,
                28_000.0,
                None,
                None,
                20_000_000,
                45.0,
                1.0,
            ),
            (
                "2026-10-23 15:00:00+0700",
                "HPG",
                27_900.0,
                28_000.0,
                26_600.0,
                26_600.0,
                28_000.0,
                -5.0,
                25_000_000,
                35.0,
                1.4,
            ),
            (
                "2026-10-22 15:00:00+0700",
                "SSI",
                25_000.0,
                25_500.0,
                24_800.0,
                25_000.0,
                None,
                None,
                12_000_000,
                50.0,
                1.0,
            ),
            (
                "2026-10-23 15:00:00+0700",
                "SSI",
                25_100.0,
                26_000.0,
                25_000.0,
                26_000.0,
                25_000.0,
                4.0,
                15_000_000,
                61.0,
                1.3,
            ),
        ]
        for r in rows:
            conn.execute(
                text("""
                    INSERT INTO stock_indicators
                        (timestamp, symbol, open, high, low, close, prev_close, pct_change, volume, rsi14, volume_ratio)
                    VALUES (:ts, :sym, :o, :h, :l, :c, :pc, :pct, :v, :rsi, :vr)
                    """),
                {
                    "ts": r[0],
                    "sym": r[1],
                    "o": r[2],
                    "h": r[3],
                    "l": r[4],
                    "c": r[5],
                    "pc": r[6],
                    "pct": r[7],
                    "v": r[8],
                    "rsi": r[9],
                    "vr": r[10],
                },
            )
        conn.execute(text("""
                INSERT INTO stock_signals
                    (timestamp, symbol, signal_type, signal_strength, close_price, pct_change, description)
                VALUES
                    ('2026-10-23 15:00:00+0700', 'FPT', 'HOSE_CEILING', 'HIGH', 107000.0, 7.0, 'Tăng trần HOSE'),
                    ('2026-10-23 15:00:00+0700', 'FPT', 'RSI_OVERBOUGHT', 'MEDIUM', 107000.0, 7.0, 'RSI quá mua'),
                    ('2026-10-23 15:00:00+0700', 'HPG', 'VOLUME_SPIKE', 'MEDIUM', 26600.0, -5.0, 'Volume spike')
                """))
    return engine


def test_dashboard_data_loaders_return_expected_hose_data() -> None:
    """Data loaders return available symbols, market summary, history, and filtered signals."""
    engine = _seed_dashboard_db()

    symbols = load_available_symbols(engine)
    assert symbols == ["VNINDEX", "FPT", "HPG", "SSI", "VCB"] or set(symbols) == {
        "VNINDEX",
        "FPT",
        "HPG",
        "SSI",
        "VCB",
    }

    trading_date, index_rows, equity_rows = load_market_summary(engine)
    assert trading_date == "2026-10-23"
    assert [r["symbol"] for r in index_rows] == ["VNINDEX"]
    assert {r["symbol"] for r in equity_rows} == {"FPT", "VCB", "HPG", "SSI"}

    fpt_hist = load_indicator_history(engine, "FPT", timeframe="1M")
    assert fpt_hist.height == 2
    assert fpt_hist.get_column("close").to_list() == [100_000.0, 107_000.0]

    all_signals = load_recent_signals(engine, limit=10)
    assert len(all_signals) == 3

    high_fpt = load_recent_signals(engine, symbol="FPT", strength="HIGH", limit=10)
    assert len(high_fpt) == 1
    assert high_fpt[0]["signal_type"] == "HOSE_CEILING"


def test_multi_symbol_returns_normalized_to_zero_percent() -> None:
    """Multi-symbol comparison normalizes all 5 symbols to 0.0% at start date."""
    engine = _seed_dashboard_db()
    compare_df = load_multi_symbol_returns(
        engine,
        symbols=["VNINDEX", "FPT", "VCB", "HPG", "SSI"],
        timeframe="1M",
    )

    assert compare_df.height == 10
    for sym, expected_end in [
        ("VNINDEX", 1.0),
        ("FPT", 7.0),
        ("VCB", 2.0),
        ("HPG", -5.0),
        ("SSI", 4.0),
    ]:
        sub = compare_df.filter(compare_df["symbol"] == sym).sort("timestamp")
        assert sub.get_column("return_pct").to_list() == [0.0, expected_end]


def test_dashboard_loaders_graceful_on_empty_or_missing_tables() -> None:
    """Dashboard loaders fall back gracefully without crashing if DB tables are missing."""
    empty_engine = create_engine("sqlite:///:memory:")
    assert len(load_available_symbols(empty_engine)) == 12
    assert load_market_summary(empty_engine) == (None, [], [])
    assert load_indicator_history(empty_engine, "FPT").is_empty()
    assert load_recent_signals(empty_engine) == []
    assert load_multi_symbol_returns(empty_engine, ["FPT", "VCB"]).is_empty()
    assert load_intraday_alerts(empty_engine) == []


def test_load_intraday_alerts_filters_by_symbol_and_type() -> None:
    """load_intraday_alerts returns filtered live HOSE anomalies sorted newest first."""
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("""
                CREATE TABLE intraday_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    detected_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    price REAL, pct_change REAL, volume INTEGER,
                    trade_value_vnd REAL, severity TEXT NOT NULL,
                    message TEXT, sent_to_telegram INTEGER NOT NULL DEFAULT 0
                )
                """))
        conn.execute(text("""
                INSERT INTO intraday_alerts
                    (detected_at, symbol, alert_type, price, pct_change, volume, trade_value_vnd, severity, message, sent_to_telegram)
                VALUES
                    ('2026-10-23 09:30:00', 'FPT', 'WHALE_TRADE', 106000.0, 6.0, 15000, 1590000000.0, 'HIGH', 'Big trade', 1),
                    ('2026-10-23 09:35:00', 'VCB', 'INTRADAY_VOL_SPIKE', 92000.0, 1.5, 50000, 4600000000.0, 'MEDIUM', 'Vol spike', 1)
                """))

    all_rows = load_intraday_alerts(engine)
    assert len(all_rows) == 2
    assert all_rows[0]["symbol"] == "VCB"

    fpt_whales = load_intraday_alerts(engine, symbol="FPT", alert_type="WHALE_TRADE")
    assert len(fpt_whales) == 1
    assert fpt_whales[0]["symbol"] == "FPT"
