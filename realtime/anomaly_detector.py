"""Intraday anomaly detector for notable HOSE trades and rapid price/volume moves."""

import html
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

import polars as pl

from alerting.templates import format_pct, format_price, format_volume
from config.symbols import RealtimeThresholdsConfig


class IntradayAlertType(StrEnum):
    """Canonical intraday anomaly types monitored on HOSE."""

    WHALE_TRADE = "WHALE_TRADE"
    INTRADAY_VOL_SPIKE = "INTRADAY_VOL_SPIKE"
    RAPID_PRICE_MOVE = "RAPID_PRICE_MOVE"
    NEAR_CEILING_FLOOR = "NEAR_CEILING_FLOOR"


@dataclass(frozen=True)
class IntradayAlert:
    """Structured anomaly alert detected during live HOSE trading hours."""

    detected_at: datetime
    symbol: str
    alert_type: IntradayAlertType
    price: float
    pct_change: float | None
    volume: int
    trade_value_vnd: float
    severity: str
    message: str


_ALERT_BADGES: dict[IntradayAlertType, tuple[str, str]] = {
    IntradayAlertType.WHALE_TRADE: ("🐋", "Lệnh Cá Mập (Big Trade)"),
    IntradayAlertType.INTRADAY_VOL_SPIKE: ("⚡", "Đột biến KL 5 phút"),
    IntradayAlertType.RAPID_PRICE_MOVE: ("🚀", "Biến động giá nhanh 5 phút"),
    IntradayAlertType.NEAR_CEILING_FLOOR: ("🔥", "Áp sát Trần / Sàn HOSE"),
}


def detect_intraday_anomalies(
    ticks_df: pl.DataFrame,
    symbol: str,
    reference_price: float | None = None,
    thresholds: RealtimeThresholdsConfig | None = None,
) -> list[IntradayAlert]:
    """Detect 4 notable intraday HOSE anomalies from matched tick records.

    1. WHALE_TRADE: single tick or 1-minute cluster value >= big_trade_value_vnd (1 tỷ VNĐ).
    2. INTRADAY_VOL_SPIKE: latest 5m volume >= ratio (3.0x) of prior 5m mean volume.
    3. RAPID_PRICE_MOVE: |price move over latest 5m| >= rapid_price_move_pct (2.0%).
    4. NEAR_CEILING_FLOOR: |price vs reference_price| >= near_limit_pct (5.5%).
    """
    if ticks_df.is_empty():
        return []

    cfg = thresholds or RealtimeThresholdsConfig()
    sym = symbol.strip().upper()
    ordered = ticks_df.sort("timestamp")

    latest_row = ordered.tail(1).to_dicts()[0]
    latest_ts: datetime = latest_row["timestamp"]
    latest_price = float(latest_row["price"])
    ref_pct: float | None = None
    if reference_price is not None and reference_price > 0.0:
        ref_pct = round(((latest_price - reference_price) / reference_price) * 100.0, 2)

    alerts: list[IntradayAlert] = []

    # 1. WHALE_TRADE: kiểm tra lệnh đơn lớn nhất hoặc cụm khớp lệnh 1 phút gần nhất
    recent_1m_cutoff = latest_ts - timedelta(minutes=1)
    recent_1m = ordered.filter(pl.col("timestamp") >= recent_1m_cutoff).with_columns(
        (pl.col("price") * pl.col("volume")).alias("trade_value")
    )
    if not recent_1m.is_empty():
        max_single_val = float(recent_1m.get_column("trade_value").max() or 0.0)
        cluster_val = float(recent_1m.get_column("trade_value").sum() or 0.0)
        cluster_vol = int(recent_1m.get_column("volume").sum() or 0)
        if (
            max_single_val >= cfg.big_trade_value_vnd
            or cluster_val >= cfg.big_trade_value_vnd
        ):
            is_single = max_single_val >= cfg.big_trade_value_vnd
            val_vnd = max_single_val if is_single else cluster_val
            val_bn = val_vnd / 1_000_000_000.0
            mode_label = "Lệnh khớp đơn lẻ" if is_single else "Cụm khớp lệnh 1 phút"
            alerts.append(
                IntradayAlert(
                    detected_at=latest_ts,
                    symbol=sym,
                    alert_type=IntradayAlertType.WHALE_TRADE,
                    price=latest_price,
                    pct_change=ref_pct,
                    volume=cluster_vol,
                    trade_value_vnd=val_vnd,
                    severity="HIGH",
                    message=(
                        f"{mode_label} giá trị {val_bn:.2f} tỷ VNĐ "
                        f"({format_volume(cluster_vol)} CP @ {format_price(latest_price)})"
                    ),
                )
            )

    # 2. INTRADAY_VOL_SPIKE: khối lượng 5 phút gần nhất vs trung bình các khung 5 phút trước
    bucketed = (
        ordered.with_columns(pl.col("timestamp").dt.truncate("5m").alias("_bucket"))
        .group_by("_bucket")
        .agg(
            [
                pl.col("volume").sum().alias("bucket_vol"),
                (pl.col("price") * pl.col("volume")).sum().alias("bucket_val"),
            ]
        )
        .sort("_bucket")
    )
    if bucketed.height >= 2:
        prior_vols = bucketed.head(bucketed.height - 1).get_column("bucket_vol")
        avg_prior = float(prior_vols.mean() or 0.0)
        last_vol = int(bucketed.get_column("bucket_vol")[-1] or 0)
        last_val = float(bucketed.get_column("bucket_val")[-1] or 0.0)
        if avg_prior > 0.0:
            ratio = last_vol / avg_prior
            if ratio >= cfg.intraday_vol_spike_ratio:
                severity = "HIGH" if ratio >= 5.0 else "MEDIUM"
                alerts.append(
                    IntradayAlert(
                        detected_at=latest_ts,
                        symbol=sym,
                        alert_type=IntradayAlertType.INTRADAY_VOL_SPIKE,
                        price=latest_price,
                        pct_change=ref_pct,
                        volume=last_vol,
                        trade_value_vnd=last_val,
                        severity=severity,
                        message=(
                            f"Khối lượng 5 phút ({format_volume(last_vol)}) "
                            f"gấp {ratio:.2f}x trung bình phiên"
                        ),
                    )
                )

    # 3. RAPID_PRICE_MOVE: biến động giá >= 2% trong vòng 5 phút gần nhất
    cutoff_5m = latest_ts - timedelta(minutes=5)
    window_5m = ordered.filter(pl.col("timestamp") >= cutoff_5m)
    if window_5m.height >= 2:
        start_price = float(window_5m.get_column("price")[0])
        if start_price > 0.0:
            move_5m_pct = ((latest_price - start_price) / start_price) * 100.0
            if abs(move_5m_pct) >= cfg.rapid_price_move_pct:
                win_vol = int(window_5m.get_column("volume").sum() or 0)
                win_val = float(
                    window_5m.select((pl.col("price") * pl.col("volume")).sum()).item()
                    or 0.0
                )
                direction = "tăng vọt" if move_5m_pct > 0 else "giảm mạnh"
                alerts.append(
                    IntradayAlert(
                        detected_at=latest_ts,
                        symbol=sym,
                        alert_type=IntradayAlertType.RAPID_PRICE_MOVE,
                        price=latest_price,
                        pct_change=round(move_5m_pct, 2),
                        volume=win_vol,
                        trade_value_vnd=win_val,
                        severity="HIGH",
                        message=(
                            f"Giá {direction} {format_pct(move_5m_pct)} trong 5 phút "
                            f"({format_price(start_price)} → {format_price(latest_price)})"
                        ),
                    )
                )

    # 4. NEAR_CEILING_FLOOR: áp sát Trần / Sàn HOSE (±7%, ngưỡng mặc định ±5.5%)
    if ref_pct is not None and abs(ref_pct) >= cfg.near_limit_pct:
        side = "🔥 Áp sát TRẦN" if ref_pct > 0 else "❄️ Áp sát SÀN"
        latest_vol = int(latest_row.get("volume") or 0)
        alerts.append(
            IntradayAlert(
                detected_at=latest_ts,
                symbol=sym,
                alert_type=IntradayAlertType.NEAR_CEILING_FLOOR,
                price=latest_price,
                pct_change=ref_pct,
                volume=latest_vol,
                trade_value_vnd=latest_price * latest_vol,
                severity="HIGH",
                message=(
                    f"{side} HOSE: {format_pct(ref_pct)} so với tham chiếu "
                    f"{format_price(reference_price)} (hiện tại {format_price(latest_price)})"
                ),
            )
        )

    return alerts


def format_intraday_telegram_message(alert: IntradayAlert) -> str:
    """Format a live HOSE intraday anomaly alert into an HTML Telegram message."""
    emoji, label = _ALERT_BADGES[alert.alert_type]
    val_bn = alert.trade_value_vnd / 1_000_000_000.0
    ts_str = alert.detected_at.strftime("%H:%M:%S %d/%m/%Y")
    return (
        f"{emoji} <b>[LIVE HOSE · {label}] {html.escape(alert.symbol)}</b> "
        f"[{html.escape(alert.severity)}]\n"
        f"• Giá: <b>{format_price(alert.price)}</b> ({format_pct(alert.pct_change)})\n"
        f"• KL / Giá trị: {format_volume(alert.volume)} CP (~{val_bn:.2f} tỷ VNĐ)\n"
        f"• Chi tiết: {html.escape(alert.message)}\n"
        f"• Thời gian: {ts_str} ICT"
    )
