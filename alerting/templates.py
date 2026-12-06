"""Telegram message templates for HOSE signals and 09:00 AM morning briefings."""

import html
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any

MAX_TELEGRAM_MESSAGE_LENGTH: int = 4096

SIGNAL_METADATA: dict[str, dict[str, str]] = {
    "GOLDEN_CROSS": {
        "emoji": "🌟",
        "label": "Golden Cross",
        "recommendation": "Xu hướng tăng trung hạn — theo dõi mua.",
    },
    "DEATH_CROSS": {
        "emoji": "⚠️",
        "label": "Death Cross",
        "recommendation": "Xu hướng giảm — quản trị rủi ro/hạ tỷ trọng.",
    },
    "RSI_OVERSOLD": {
        "emoji": "🟢",
        "label": "RSI Quá bán",
        "recommendation": "Vùng quá bán (<30) — quan sát nhịp hồi.",
    },
    "RSI_OVERBOUGHT": {
        "emoji": "🔴",
        "label": "RSI Quá mua",
        "recommendation": "Vùng quá mua (>70) — cân nhắc chốt lời.",
    },
    "VOLUME_SPIKE": {
        "emoji": "📊",
        "label": "Đột biến KL",
        "recommendation": "Dòng tiền đột biến — theo dõi xác nhận giá.",
    },
    "BB_BREAKOUT_UPPER": {
        "emoji": "🚀",
        "label": "Vượt BB trên",
        "recommendation": "Bứt phá biên trên — theo dõi đà tăng.",
    },
    "BB_BREAKOUT_LOWER": {
        "emoji": "📉",
        "label": "Thủng BB dưới",
        "recommendation": "Thủng biên dưới — thận trọng bắt đáy.",
    },
    "HOSE_CEILING": {
        "emoji": "🔥",
        "label": "Tăng trần HOSE",
        "recommendation": "Cận/chạm trần HOSE (+7%) — lực cầu rất mạnh.",
    },
    "HOSE_FLOOR": {
        "emoji": "❄️",
        "label": "Giảm sàn HOSE",
        "recommendation": "Cận/chạm sàn HOSE (-7%) — áp lực bán mạnh.",
    },
}

_DEFAULT_SIGNAL_META: dict[str, str] = {
    "emoji": "🔔",
    "label": "Tín hiệu",
    "recommendation": "Theo dõi thêm diễn biến phiên kế tiếp.",
}


def format_price(value: float | None, is_index: bool = False) -> str:
    """Format a HOSE stock price in VND or a market index in points."""
    if value is None:
        return "N/A"
    if is_index:
        return f"{value:,.2f}"
    return f"{round(value):,} VNĐ"


def format_pct(pct: float | None) -> str:
    """Format percentage change with explicit sign."""
    if pct is None:
        return "N/A"
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.2f}%"


def format_volume(volume: int | float | None) -> str:
    """Format trading volume compactly (e.g. 12.5M or 850K)."""
    if volume is None:
        return "N/A"
    vol = float(volume)
    if vol >= 1_000_000:
        return f"{vol / 1_000_000:.2f}M"
    if vol >= 1_000:
        return f"{vol / 1_000:.1f}K"
    return f"{int(vol)}"


def _format_timestamp(ts: datetime | date | str) -> str:
    """Format timestamp concisely for Telegram display."""
    if isinstance(ts, datetime):
        return ts.strftime("%d/%m/%Y %H:%M")
    if isinstance(ts, date):
        return ts.strftime("%d/%m/%Y")
    return str(ts)[:16]


def format_signal_message(
    symbol: str,
    signal_type: str,
    close_price: float | None,
    pct_change: float | None,
    description: str,
    timestamp: datetime | date | str,
    is_index: bool = False,
) -> str:
    """Format a concise (< 200 chars) HTML Telegram alert for one trading signal."""
    meta = SIGNAL_METADATA.get(signal_type, _DEFAULT_SIGNAL_META)
    sym_escaped = html.escape(symbol.strip().upper())
    price_str = format_price(close_price, is_index=is_index)
    pct_str = format_pct(pct_change)
    ts_str = html.escape(_format_timestamp(timestamp))
    short_desc = html.escape(description.strip())
    if len(short_desc) > 55:
        short_desc = short_desc[:52].rstrip() + "..."

    return (
        f"{meta['emoji']} <b>[{meta['label']}] {sym_escaped}</b>\n"
        f"Giá: {price_str} ({pct_str}) | {ts_str}\n"
        f"{short_desc}\n"
        f"💡 {meta['recommendation']}"
    )


def split_telegram_message(
    text: str,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[str]:
    """Split a long Telegram message into chunks <= max_length along line boundaries."""
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for line in text.splitlines():
        line_len = len(line) + (1 if current_lines else 0)
        if current_len + line_len > max_length:
            if current_lines:
                chunks.append("\n".join(current_lines))
                current_lines = []
                current_len = 0
            while len(line) > max_length:
                chunks.append(line[:max_length])
                line = line[max_length:]
            if line:
                current_lines = [line]
                current_len = len(line)
        else:
            current_lines.append(line)
            current_len += line_len

    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks


def format_morning_briefing(
    trading_date: date | str,
    index_rows: Sequence[Mapping[str, Any]],
    equity_rows: Sequence[Mapping[str, Any]],
    signal_rows: Sequence[Mapping[str, Any]],
    hose_limit_pct: float = 6.5,
) -> list[str]:
    """Build the 09:00 AM ICT HOSE Morning Briefing covering the previous trading session.

    Args:
        trading_date: Actual date of the previous HOSE session (skips weekends/holidays).
        index_rows: Indicator rows for market indices (VNINDEX, VN30).
        equity_rows: Indicator rows for HOSE watchlist equities.
        signal_rows: Signal rows detected for the trading_date.
        hose_limit_pct: Threshold for highlighting ceiling/floor moves (default 6.5%).

    Returns:
        List of Telegram HTML messages, each guaranteed <= 4096 characters.
    """
    date_label = (
        trading_date.strftime("%d/%m/%Y")
        if isinstance(trading_date, date)
        else str(trading_date)
    )
    lines: list[str] = [
        f"☀️ <b>BẢN TIN SÁNG HOSE — Biến động phiên {html.escape(date_label)}</b>",
        "<i>(Gửi tự động 09:00 giờ Việt Nam trước giờ khớp lệnh)</i>",
        "",
    ]

    # 1. Chỉ số thị trường (VNINDEX / VN30)
    if index_rows:
        lines.append("📌 <b>CHỈ SỐ THỊ TRƯỜNG</b>")
        for row in index_rows:
            sym = html.escape(str(row["symbol"]))
            pct = row.get("pct_change")
            icon = "🟢" if (pct or 0) > 0 else ("🔴" if (pct or 0) < 0 else "🟡")
            lines.append(
                f"  {icon} <b>{sym}</b>: {format_price(row.get('close'), is_index=True)} "
                f"({format_pct(pct)}) | KL: {format_volume(row.get('volume'))}"
            )
        lines.append("")

    # 2. Top tăng mạnh / giảm mạnh watchlist HOSE
    valid_equities = [row for row in equity_rows if row.get("pct_change") is not None]
    if valid_equities:
        sorted_desc = sorted(
            valid_equities, key=lambda r: float(r["pct_change"]), reverse=True
        )
        top_gainers = sorted_desc[:3]
        top_losers = sorted(valid_equities, key=lambda r: float(r["pct_change"]))[:3]

        lines.append("📈 <b>TOP TĂNG MẠNH (WATCHLIST HOSE)</b>")
        for row in top_gainers:
            pct = float(row["pct_change"])
            badge = " 🔥TRẦN" if pct >= hose_limit_pct else ""
            lines.append(
                f"  • <b>{html.escape(str(row['symbol']))}</b>: "
                f"{format_price(row.get('close'))} ({format_pct(pct)}){badge}"
            )
        lines.append("")

        lines.append("📉 <b>TOP GIẢM MẠNH (WATCHLIST HOSE)</b>")
        for row in top_losers:
            pct = float(row["pct_change"])
            badge = " ❄️SÀN" if pct <= -hose_limit_pct else ""
            lines.append(
                f"  • <b>{html.escape(str(row['symbol']))}</b>: "
                f"{format_price(row.get('close'))} ({format_pct(pct)}){badge}"
            )
        lines.append("")

    # 3. Tín hiệu kỹ thuật & Đột biến nổi bật
    lines.append("🔔 <b>TÍN HIỆU ĐÁNG CHÚ Ý</b>")
    if not signal_rows:
        lines.append("  • Không có tín hiệu kỹ thuật nổi bật trong phiên trước.")
    else:
        strength_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
        ordered_signals = sorted(
            signal_rows,
            key=lambda r: (
                strength_rank.get(str(r.get("signal_strength", "LOW")), 3),
                str(r.get("symbol", "")),
            ),
        )
        for sig in ordered_signals:
            sig_type = str(sig["signal_type"])
            meta = SIGNAL_METADATA.get(sig_type, _DEFAULT_SIGNAL_META)
            sym = html.escape(str(sig["symbol"]))
            strength = html.escape(str(sig.get("signal_strength", "MEDIUM")))
            desc = html.escape(str(sig.get("description", "")))
            lines.append(
                f"  {meta['emoji']} <b>{sym}</b> [{strength}] — {meta['label']}: {desc}"
            )

    lines.extend(
        [
            "",
            "<i>⚠️ Thông tin chỉ phục vụ mục đích học tập & theo dõi dữ liệu, không phải khuyến nghị đầu tư.</i>",
        ]
    )
    full_message = "\n".join(lines)
    return split_telegram_message(full_message)
