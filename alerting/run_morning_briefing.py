"""Entrypoint for the 09:00 AM ICT HOSE Morning Briefing & Signal Alerts."""

import argparse
import logging
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from alerting.deduplicator import AlertDeduplicator
from alerting.telegram_bot import TelegramBotClient
from alerting.templates import format_morning_briefing, format_signal_message
from config.settings import settings
from config.symbols import load_symbols_config

logger = logging.getLogger(__name__)

MORNING_BRIEFING_SYMBOL: str = "HOSE_MARKET"
MORNING_BRIEFING_SIGNAL_TYPE: str = "MORNING_BRIEFING"

_LATEST_SESSION_TS_SQL = text("SELECT MAX(timestamp) FROM stock_indicators")

_INDICATORS_FOR_DATE_SQL = text("""
    SELECT timestamp, symbol, open, high, low, close, prev_close, pct_change, volume
    FROM stock_indicators
    WHERE SUBSTR(CAST(timestamp AS TEXT), 1, 10) = :trading_date
    ORDER BY symbol ASC
    """)

_SIGNALS_FOR_DATE_SQL = text("""
    SELECT timestamp, symbol, signal_type, signal_strength,
           close_price, pct_change, description
    FROM stock_signals
    WHERE SUBSTR(CAST(timestamp AS TEXT), 1, 10) = :trading_date
    ORDER BY symbol ASC, signal_type ASC
    """)


@dataclass(frozen=True)
class BriefingRunResult:
    """Result summary of running the 09:00 AM HOSE morning briefing."""

    status: str
    trading_date: str | None
    messages_sent: int
    signals_count: int
    skipped_duplicate: bool = False
    preview_messages: tuple[str, ...] = ()


def _extract_iso_date(raw_ts: Any) -> str:
    """Extract 'YYYY-MM-DD' date string from a DB timestamp or string."""
    if isinstance(raw_ts, datetime):
        return raw_ts.date().isoformat()
    if isinstance(raw_ts, date):
        return raw_ts.isoformat()
    return str(raw_ts)[:10]


def fetch_latest_hose_session_data(
    engine: Engine,
    index_symbols: set[str],
    target_date: date | str | None = None,
) -> tuple[
    str | None, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]
]:
    """Fetch indicators and signals for the most recent HOSE trading session in Gold DB.

    Automatically resolves the last actual trading session (e.g. Friday when called
    on Monday at 09:00 AM ICT, or last session prior to a Vietnamese holiday).
    """
    with engine.connect() as conn:
        if target_date is not None:
            trading_date_str = _extract_iso_date(target_date)
        else:
            latest_ts = conn.execute(_LATEST_SESSION_TS_SQL).scalar()
            if latest_ts is None:
                return None, [], [], []
            trading_date_str = _extract_iso_date(latest_ts)

        ind_rows = [
            dict(row._mapping)
            for row in conn.execute(
                _INDICATORS_FOR_DATE_SQL, {"trading_date": trading_date_str}
            ).fetchall()
        ]
        sig_rows = [
            dict(row._mapping)
            for row in conn.execute(
                _SIGNALS_FOR_DATE_SQL, {"trading_date": trading_date_str}
            ).fetchall()
        ]

    normalized_indices = {s.strip().upper() for s in index_symbols}
    index_rows = [r for r in ind_rows if str(r["symbol"]).upper() in normalized_indices]
    equity_rows = [
        r for r in ind_rows if str(r["symbol"]).upper() not in normalized_indices
    ]
    return trading_date_str, index_rows, equity_rows, sig_rows


def run_morning_briefing(
    engine: Engine | None = None,
    bot_client: TelegramBotClient | None = None,
    deduplicator: AlertDeduplicator | None = None,
    symbols_path: Path | str | None = None,
    target_date: date | str | None = None,
    send_individual_signals: bool = False,
    dry_run: bool = False,
) -> BriefingRunResult:
    """Build and deliver the 09:00 AM ICT HOSE previous-session briefing to Telegram.

    Args:
        engine: Optional SQLAlchemy Engine (defaults to settings.postgres_url).
        bot_client: Optional TelegramBotClient instance.
        deduplicator: Optional AlertDeduplicator instance.
        symbols_path: Optional path to symbols YAML file.
        target_date: Optional specific trading date 'YYYY-MM-DD' to report.
        send_individual_signals: If True, also sends individual alerts per unsent signal.
        dry_run: If True, prints formatted briefing without calling Telegram or writing DB.

    Returns:
        BriefingRunResult describing delivery outcome.
    """
    cfg = load_symbols_config(symbols_path)
    db_engine = engine or create_engine(settings.postgres_url, pool_pre_ping=True)
    dedup = deduplicator or AlertDeduplicator(engine=db_engine)
    bot = bot_client or TelegramBotClient()

    trading_date_str, index_rows, equity_rows, signal_rows = (
        fetch_latest_hose_session_data(
            engine=db_engine,
            index_symbols=set(cfg.index_symbols),
            target_date=target_date,
        )
    )
    if trading_date_str is None or (not index_rows and not equity_rows):
        logger.warning("Chưa có dữ liệu Gold HOSE trong DB để gửi bản tin sáng.")
        return BriefingRunResult(
            status="no_data",
            trading_date=trading_date_str,
            messages_sent=0,
            signals_count=0,
        )

    if not dry_run and dedup.is_already_sent(
        MORNING_BRIEFING_SYMBOL,
        MORNING_BRIEFING_SIGNAL_TYPE,
        trading_date_str,
    ):
        logger.info(
            "Bản tin sáng HOSE cho phiên %s đã được gửi trước đó — bỏ qua chống trùng.",
            trading_date_str,
        )
        return BriefingRunResult(
            status="skipped",
            trading_date=trading_date_str,
            messages_sent=0,
            signals_count=len(signal_rows),
            skipped_duplicate=True,
        )

    briefing_chunks = format_morning_briefing(
        trading_date=date.fromisoformat(trading_date_str),
        index_rows=index_rows,
        equity_rows=equity_rows,
        signal_rows=signal_rows,
        hose_limit_pct=cfg.market.price_limit_pct - 0.5,
    )

    if dry_run:
        for idx, msg in enumerate(briefing_chunks, start=1):
            print(
                f"--- [DRY-RUN] Morning Briefing chunk {idx}/{len(briefing_chunks)} ---"
            )
            print(msg)
        return BriefingRunResult(
            status="dry_run",
            trading_date=trading_date_str,
            messages_sent=0,
            signals_count=len(signal_rows),
            preview_messages=tuple(briefing_chunks),
        )

    sent_count = 0
    all_chunks_ok = True
    for chunk in briefing_chunks:
        if bot.send_message(text=chunk, parse_mode="HTML"):
            sent_count += 1
        else:
            all_chunks_ok = False

    if all_chunks_ok and sent_count > 0:
        dedup.record_alert(
            symbol=MORNING_BRIEFING_SYMBOL,
            signal_type=MORNING_BRIEFING_SIGNAL_TYPE,
            alert_date=trading_date_str,
            message="\n\n".join(briefing_chunks),
            status="SENT",
        )

    if send_individual_signals and signal_rows:
        unsent_signals = dedup.filter_unsent_signals(signal_rows, trading_date_str)
        for sig in unsent_signals:
            sym = str(sig["symbol"]).upper()
            sig_msg = format_signal_message(
                symbol=sym,
                signal_type=str(sig["signal_type"]),
                close_price=sig.get("close_price"),
                pct_change=sig.get("pct_change"),
                description=str(sig.get("description", "")),
                timestamp=sig.get("timestamp", trading_date_str),
                is_index=cfg.is_index(sym),
            )
            if bot.send_message(text=sig_msg, parse_mode="HTML"):
                sent_count += 1
                dedup.record_alert(
                    symbol=sym,
                    signal_type=str(sig["signal_type"]),
                    alert_date=trading_date_str,
                    message=sig_msg,
                    status="SENT",
                )

    status = "sent" if all_chunks_ok else "partial_or_failed"
    logger.info(
        "Hoàn tất gửi bản tin sáng HOSE | trading_date=%s | status=%s | messages_sent=%d",
        trading_date_str,
        status,
        sent_count,
    )
    return BriefingRunResult(
        status=status,
        trading_date=trading_date_str,
        messages_sent=sent_count,
        signals_count=len(signal_rows),
        preview_messages=tuple(briefing_chunks),
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for running the 09:00 AM HOSE briefing."""
    parser = argparse.ArgumentParser(
        description="Send 09:00 AM ICT HOSE previous-session briefing to Telegram."
    )
    parser.add_argument(
        "--date",
        dest="target_date",
        type=str,
        default=None,
        help="Ngày phiên giao dịch cụ thể YYYY-MM-DD (mặc định lấy phiên gần nhất).",
    )
    parser.add_argument(
        "--individual-signals",
        action="store_true",
        help="Gửi thêm tin nhắn riêng cho từng tín hiệu kỹ thuật chưa gửi.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chỉ in nội dung bản tin ra màn hình, không gửi Telegram thật.",
    )
    return parser


def main() -> None:
    """CLI entrypoint for python -m alerting.run_morning_briefing."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    args = _build_arg_parser().parse_args()
    run_morning_briefing(
        target_date=args.target_date,
        send_individual_signals=args.individual_signals,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
