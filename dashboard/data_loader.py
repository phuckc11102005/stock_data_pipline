"""Gold Layer PostgreSQL data loader for the HOSE Streamlit Dashboard."""

import logging
from datetime import date, datetime, timedelta
from typing import Any

import polars as pl
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from config.settings import settings
from config.symbols import load_symbols_config

logger = logging.getLogger(__name__)

TIMEFRAME_DAYS: dict[str, int] = {
    "1M": 30,
    "3M": 90,
    "6M": 180,
    "1Y": 365,
    "2Y": 730,
}

_DISTINCT_SYMBOLS_SQL = text(
    "SELECT DISTINCT symbol FROM stock_indicators ORDER BY symbol ASC"
)

_LATEST_TS_SQL = text("SELECT MAX(timestamp) FROM stock_indicators")

_SESSION_SNAPSHOT_SQL = text("""
    SELECT timestamp, symbol, open, high, low, close, prev_close, pct_change, volume,
           rsi14, volume_ratio
    FROM stock_indicators
    WHERE SUBSTR(CAST(timestamp AS TEXT), 1, 10) = :trading_date
    ORDER BY symbol ASC
    """)

_INDICATOR_HISTORY_SQL = text("""
    SELECT timestamp, symbol, open, high, low, close, prev_close, pct_change, volume,
           sma20, sma50, sma200, ema12, ema26, rsi14,
           macd, macd_signal, macd_hist,
           bb_upper, bb_middle, bb_lower,
           vol_sma20, volume_ratio
    FROM stock_indicators
    WHERE symbol = :symbol
      AND SUBSTR(CAST(timestamp AS TEXT), 1, 10) >= :cutoff_date
    ORDER BY timestamp ASC
    """)


def create_dashboard_engine(postgres_url: str | None = None) -> Engine:
    """Create a SQLAlchemy Engine pointing to the Gold PostgreSQL database."""
    return create_engine(postgres_url or settings.postgres_url, pool_pre_ping=True)


def _extract_iso_date(raw_ts: Any) -> str:
    """Extract 'YYYY-MM-DD' date string from a DB timestamp or ISO string."""
    if isinstance(raw_ts, datetime):
        return raw_ts.date().isoformat()
    if isinstance(raw_ts, date):
        return raw_ts.isoformat()
    return str(raw_ts)[:10]


def load_available_symbols(engine: Engine) -> list[str]:
    """Return available HOSE symbols from DB, falling back to config/symbols.yaml."""
    fallback = load_symbols_config().all_symbols
    try:
        with engine.connect() as conn:
            rows = conn.execute(_DISTINCT_SYMBOLS_SQL).fetchall()
        db_symbols = [str(r[0]).upper() for r in rows if r[0]]
        if db_symbols:
            ordered = [s for s in fallback if s in db_symbols]
            extras = sorted(s for s in db_symbols if s not in ordered)
            return ordered + extras
    except SQLAlchemyError as exc:
        logger.warning("Không thể đọc danh sách mã từ PostgreSQL: %s", exc)
    return fallback


def load_market_summary(
    engine: Engine,
    index_symbols: set[str] | None = None,
) -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Load latest trading date, index rows (VNINDEX/VN30), and HOSE watchlist snapshot."""
    indices = (
        {s.upper() for s in index_symbols}
        if index_symbols is not None
        else set(load_symbols_config().index_symbols)
    )
    try:
        with engine.connect() as conn:
            latest_ts = conn.execute(_LATEST_TS_SQL).scalar()
            if latest_ts is None:
                return None, [], []
            trading_date = _extract_iso_date(latest_ts)
            rows = [
                dict(row._mapping)
                for row in conn.execute(
                    _SESSION_SNAPSHOT_SQL, {"trading_date": trading_date}
                ).fetchall()
            ]
    except SQLAlchemyError as exc:
        logger.warning("Không thể tải tổng quan phiên HOSE từ PostgreSQL: %s", exc)
        return None, [], []

    index_rows = [r for r in rows if str(r["symbol"]).upper() in indices]
    equity_rows = [r for r in rows if str(r["symbol"]).upper() not in indices]
    return trading_date, index_rows, equity_rows


def load_indicator_history(
    engine: Engine,
    symbol: str,
    timeframe: str = "6M",
) -> pl.DataFrame:
    """Load OHLCV + indicator history for one symbol within the selected timeframe."""
    lookback_days = TIMEFRAME_DAYS.get(timeframe, 180)
    try:
        with engine.connect() as conn:
            latest_ts = conn.execute(_LATEST_TS_SQL).scalar()
            if latest_ts is None:
                return pl.DataFrame()
            anchor = date.fromisoformat(_extract_iso_date(latest_ts))
            cutoff = (anchor - timedelta(days=lookback_days)).isoformat()
            rows = [
                dict(row._mapping)
                for row in conn.execute(
                    _INDICATOR_HISTORY_SQL,
                    {"symbol": symbol.strip().upper(), "cutoff_date": cutoff},
                ).fetchall()
            ]
    except SQLAlchemyError as exc:
        logger.warning("Không thể tải lịch sử chỉ số cho %s: %s", symbol, exc)
        return pl.DataFrame()

    if not rows:
        return pl.DataFrame()

    df = pl.DataFrame(rows)
    if df.schema.get("timestamp") == pl.Utf8:
        df = df.with_columns(
            pl.col("timestamp").str.slice(0, 19).str.to_datetime(strict=False)
        )
    return df.sort("timestamp")


def load_recent_signals(
    engine: Engine,
    symbol: str | None = None,
    strength: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Load most recent trading signals from stock_signals with optional filters."""
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    if symbol and symbol != "ALL":
        clauses.append("symbol = :symbol")
        params["symbol"] = symbol.strip().upper()
    if strength and strength != "ALL":
        clauses.append("signal_strength = :strength")
        params["strength"] = strength.strip().upper()

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = text(f"""
        SELECT timestamp, symbol, signal_type, signal_strength,
               close_price, pct_change, description
        FROM stock_signals
        {where_sql}
        ORDER BY timestamp DESC, id DESC
        LIMIT :limit
        """)

    try:
        with engine.connect() as conn:
            return [
                dict(row._mapping) for row in conn.execute(query, params).fetchall()
            ]
    except SQLAlchemyError as exc:
        logger.warning("Không thể tải lịch sử cảnh báo từ PostgreSQL: %s", exc)
        return []


def load_multi_symbol_returns(
    engine: Engine,
    symbols: list[str],
    timeframe: str = "6M",
) -> pl.DataFrame:
    """Load and normalize cumulative % return (starting at 0.0%) for multiple symbols."""
    if not symbols:
        return pl.DataFrame()

    frames: list[pl.DataFrame] = []
    for sym in symbols:
        hist = load_indicator_history(engine=engine, symbol=sym, timeframe=timeframe)
        if hist.is_empty():
            continue
        valid = hist.select(["timestamp", "symbol", "close"]).filter(
            pl.col("close").is_not_null() & (pl.col("close") > 0.0)
        )
        if valid.is_empty():
            continue
        base_close = float(valid.get_column("close")[0])
        normalized = valid.with_columns(
            (((pl.col("close") / base_close) - 1.0) * 100.0)
            .round(2)
            .alias("return_pct")
        )
        frames.append(normalized)

    if not frames:
        return pl.DataFrame()

    return pl.concat(frames, how="vertical").sort(["symbol", "timestamp"])


def load_intraday_alerts(
    engine: Engine,
    symbol: str | None = None,
    alert_type: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Load live intraday anomaly alerts from PostgreSQL intraday_alerts."""
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    if symbol and symbol != "ALL":
        clauses.append("symbol = :symbol")
        params["symbol"] = symbol.strip().upper()
    if alert_type and alert_type != "ALL":
        clauses.append("alert_type = :alert_type")
        params["alert_type"] = alert_type.strip().upper()

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = text(f"""
        SELECT detected_at, symbol, alert_type, price, pct_change,
               volume, trade_value_vnd, severity, message, sent_to_telegram
        FROM intraday_alerts
        {where_sql}
        ORDER BY detected_at DESC, id DESC
        LIMIT :limit
        """)

    try:
        with engine.connect() as conn:
            return [
                dict(row._mapping) for row in conn.execute(query, params).fetchall()
            ]
    except SQLAlchemyError as exc:
        logger.warning("Không thể tải cảnh báo intraday từ PostgreSQL: %s", exc)
        return []
