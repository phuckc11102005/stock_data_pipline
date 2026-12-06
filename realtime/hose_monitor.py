"""Near Real-Time Intraday HOSE monitor worker with cooldown guard and Telegram alerts."""

import argparse
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from alerting.telegram_bot import TelegramBotClient
from config.settings import settings
from config.symbols import load_symbols_config
from ingestion.storage.minio_client import BRONZE_BUCKET, MinIOClient
from realtime.anomaly_detector import (
    IntradayAlert,
    detect_intraday_anomalies,
    format_intraday_telegram_message,
)
from realtime.intraday_fetcher import HOSEIntradayFetcher
from realtime.schedule import (
    ICT_TIMEZONE,
    get_hose_session_status,
    is_hose_trading_hours,
)

logger = logging.getLogger(__name__)

_INSERT_INTRADAY_ALERT_SQL = text("""
    INSERT INTO intraday_alerts (
        detected_at, symbol, alert_type, price, pct_change,
        volume, trade_value_vnd, severity, message, sent_to_telegram
    )
    VALUES (
        :detected_at, :symbol, :alert_type, :price, :pct_change,
        :volume, :trade_value_vnd, :severity, :message, :sent_to_telegram
    )
    """)

_LATEST_REF_PRICES_SQL = text("""
    SELECT si.symbol, si.close
    FROM stock_indicators si
    INNER JOIN (
        SELECT symbol, MAX(timestamp) AS max_ts
        FROM stock_indicators
        GROUP BY symbol
    ) latest
      ON si.symbol = latest.symbol AND si.timestamp = latest.max_ts
    """)


def build_intraday_bronze_path(symbol: str, snapshot_time: datetime) -> str:
    """Build Bronze intraday snapshot path: intraday/{SYMBOL}/{YYYY-MM-DD}/{HHMM}.parquet."""
    sym = symbol.strip().upper()
    date_part = snapshot_time.strftime("%Y-%m-%d")
    time_part = snapshot_time.strftime("%H%M")
    return f"intraday/{sym}/{date_part}/{time_part}.parquet"


class IntradayCooldownGuard:
    """Cooldown anti-spam guard preventing repeated alerts within cooldown_minutes."""

    def __init__(self, cooldown_minutes: int = 15) -> None:
        """Initialize cooldown guard with per-(symbol, alert_type) window."""
        self.cooldown_minutes = cooldown_minutes
        self._last_sent: dict[tuple[str, str], datetime] = {}

    def is_in_cooldown(
        self,
        symbol: str,
        alert_type: str,
        now: datetime,
    ) -> bool:
        """Return True if (symbol, alert_type) was alerted within cooldown_minutes."""
        key = (symbol.strip().upper(), alert_type.strip().upper())
        previous = self._last_sent.get(key)
        if previous is None:
            return False
        delta = now - previous
        return delta < timedelta(minutes=self.cooldown_minutes)

    def mark_sent(self, symbol: str, alert_type: str, sent_at: datetime) -> None:
        """Record timestamp of an emitted alert for cooldown tracking."""
        key = (symbol.strip().upper(), alert_type.strip().upper())
        self._last_sent[key] = sent_at


def load_reference_prices(engine: Engine) -> dict[str, float]:
    """Load latest EOD closing price per symbol from stock_indicators as HOSE reference."""
    try:
        with engine.connect() as conn:
            rows = conn.execute(_LATEST_REF_PRICES_SQL).fetchall()
        return {
            str(r[0]).upper(): float(r[1])
            for r in rows
            if r[0] is not None and r[1] is not None
        }
    except SQLAlchemyError as exc:
        logger.warning("Không thể đọc giá tham chiếu từ stock_indicators: %s", exc)
        return {}


def persist_intraday_alert(
    engine: Engine,
    alert: IntradayAlert,
    sent_to_telegram: bool,
) -> None:
    """Insert a detected intraday anomaly alert into PostgreSQL intraday_alerts."""
    with engine.begin() as conn:
        conn.execute(
            _INSERT_INTRADAY_ALERT_SQL,
            {
                "detected_at": alert.detected_at.isoformat(),
                "symbol": alert.symbol,
                "alert_type": alert.alert_type.value,
                "price": alert.price,
                "pct_change": alert.pct_change,
                "volume": alert.volume,
                "trade_value_vnd": alert.trade_value_vnd,
                "severity": alert.severity,
                "message": alert.message,
                "sent_to_telegram": sent_to_telegram,
            },
        )


def run_intraday_poll_cycle(
    fetcher: HOSEIntradayFetcher | None = None,
    storage: MinIOClient | None = None,
    engine: Engine | None = None,
    bot_client: TelegramBotClient | None = None,
    cooldown: IntradayCooldownGuard | None = None,
    symbols_path: Path | str | None = None,
    symbols_override: list[str] | None = None,
    dry_run: bool = False,
    save_snapshots: bool = True,
    request_delay: float = 0.5,
    now: datetime | None = None,
) -> list[IntradayAlert]:
    """Execute one polling sweep across HOSE watchlist tickers.

    Fetches matched ticks, optionally archives Bronze snapshot to MinIO, runs
    anomaly detection, applies cooldown anti-spam, sends Telegram alerts, and
    persists records into intraday_alerts.
    """
    cfg = load_symbols_config(symbols_path)
    rt_cfg = cfg.realtime_hose
    cycle_time = now or datetime.now(ICT_TIMEZONE)

    symbols = cfg.equity_symbols
    if symbols_override:
        allowed = {s.strip().upper() for s in symbols_override}
        symbols = [s for s in symbols if s in allowed]

    intraday_fetcher = fetcher or HOSEIntradayFetcher()
    minio_client = storage or (
        MinIOClient() if save_snapshots and not dry_run else None
    )
    db_engine = engine or (
        create_engine(settings.postgres_url, pool_pre_ping=True)
        if not dry_run
        else None
    )
    bot = bot_client or TelegramBotClient()
    guard = cooldown or IntradayCooldownGuard(cooldown_minutes=rt_cfg.cooldown_minutes)

    ref_prices = load_reference_prices(db_engine) if db_engine is not None else {}
    emitted_alerts: list[IntradayAlert] = []

    for idx, symbol in enumerate(symbols):
        if idx > 0 and request_delay > 0:
            time.sleep(request_delay)

        try:
            ticks_df = intraday_fetcher.fetch_intraday(symbol)
            if ticks_df.is_empty():
                continue

            if save_snapshots and minio_client is not None:
                snap_path = build_intraday_bronze_path(symbol, cycle_time)
                minio_client.upload_parquet(
                    ticks_df,
                    bucket=BRONZE_BUCKET,
                    path=snap_path,
                )

            detected = detect_intraday_anomalies(
                ticks_df=ticks_df,
                symbol=symbol,
                reference_price=ref_prices.get(symbol),
                thresholds=rt_cfg.thresholds,
            )

            for alert in detected:
                if guard.is_in_cooldown(
                    alert.symbol, alert.alert_type.value, cycle_time
                ):
                    logger.debug(
                        "Bỏ qua intraday alert do còn cooldown %d phút | symbol=%s | type=%s",
                        guard.cooldown_minutes,
                        alert.symbol,
                        alert.alert_type.value,
                    )
                    continue

                tg_text = format_intraday_telegram_message(alert)
                sent_ok = False
                if dry_run:
                    print(f"[DRY-RUN INTRADAY] {tg_text}")
                else:
                    sent_ok = bot.send_message(text=tg_text, parse_mode="HTML")
                    if db_engine is not None:
                        persist_intraday_alert(
                            db_engine, alert, sent_to_telegram=sent_ok
                        )

                guard.mark_sent(alert.symbol, alert.alert_type.value, cycle_time)
                emitted_alerts.append(alert)
        except Exception as exc:
            logger.error("Lỗi poll intraday cho %s: %s", symbol, exc)

    logger.info(
        "Hoàn tất vòng poll intraday HOSE | symbols=%d | alerts_emitted=%d | dry_run=%s",
        len(symbols),
        len(emitted_alerts),
        dry_run,
    )
    return emitted_alerts


def run_monitor_loop(
    once: bool = False,
    dry_run: bool = False,
    force_outside_hours: bool = False,
    symbols_override: list[str] | None = None,
) -> None:
    """Run continuous HOSE intraday monitor loop (sleeping gently outside market hours)."""
    cfg = load_symbols_config()
    rt_cfg = cfg.realtime_hose
    guard = IntradayCooldownGuard(cooldown_minutes=rt_cfg.cooldown_minutes)

    logger.info(
        "Khởi động HOSE Near Real-Time Intraday Monitor | poll=%ds | cooldown=%dm",
        rt_cfg.poll_interval_seconds,
        rt_cfg.cooldown_minutes,
    )

    while True:
        is_open, status_label = get_hose_session_status()
        in_window = is_hose_trading_hours(sessions=rt_cfg.trading_sessions_ict)

        if in_window or force_outside_hours or once:
            logger.info("Trạng thái sàn: %s — thực hiện vòng poll...", status_label)
            run_intraday_poll_cycle(
                cooldown=guard,
                symbols_override=symbols_override,
                dry_run=dry_run,
            )
        else:
            logger.info(
                "Ngoài giờ giao dịch HOSE (%s) — tạm nghỉ %ds.",
                status_label,
                rt_cfg.poll_interval_seconds,
            )

        if once:
            break
        time.sleep(rt_cfg.poll_interval_seconds)


def _build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for running the HOSE realtime monitor."""
    parser = argparse.ArgumentParser(
        description="Near Real-Time Intraday HOSE Monitor Worker."
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Chạy đúng 1 vòng poll rồi thoát (tiện kiểm thử bất kỳ lúc nào).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chỉ in cảnh báo ra màn hình, không gửi Telegram và không ghi DB/MinIO.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Cho phép poll cả ngoài giờ giao dịch HOSE.",
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Chỉ theo dõi danh sách mã cụ thể (VD: --symbols FPT VCB HPG).",
    )
    return parser


def main() -> None:
    """CLI entrypoint for python -m realtime.hose_monitor."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    args = _build_arg_parser().parse_args()
    run_monitor_loop(
        once=args.once,
        dry_run=args.dry_run,
        force_outside_hours=args.force,
        symbols_override=args.symbols,
    )


if __name__ == "__main__":
    main()
