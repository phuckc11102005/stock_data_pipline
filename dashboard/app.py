"""HOSE Stock Data Pipeline & Alerting System — Streamlit Dashboard."""

from typing import Any

import streamlit as st

from alerting.templates import format_pct, format_price, format_volume
from config.symbols import load_symbols_config
from dashboard.charts import build_comparison_chart, build_technical_chart
from dashboard.data_loader import (
    TIMEFRAME_DAYS,
    create_dashboard_engine,
    load_available_symbols,
    load_indicator_history,
    load_intraday_alerts,
    load_market_summary,
    load_multi_symbol_returns,
    load_recent_signals,
)
from realtime.anomaly_detector import IntradayAlertType
from realtime.schedule import get_hose_session_status

CACHE_TTL_SECONDS: int = 300
INTRADAY_CACHE_TTL_SECONDS: int = 60


@st.cache_resource
def _get_db_engine() -> Any:
    """Create and cache a shared SQLAlchemy engine for the Streamlit session."""
    return create_dashboard_engine()


@st.cache_data(ttl=CACHE_TTL_SECONDS)
def _cached_symbols() -> list[str]:
    return load_available_symbols(_get_db_engine())


@st.cache_data(ttl=CACHE_TTL_SECONDS)
def _cached_market_summary() -> (
    tuple[str | None, list[dict[str, Any]], list[dict[str, Any]]]
):
    return load_market_summary(_get_db_engine())


@st.cache_data(ttl=CACHE_TTL_SECONDS)
def _cached_indicator_history(symbol: str, timeframe: str) -> list[dict[str, Any]]:
    df = load_indicator_history(_get_db_engine(), symbol=symbol, timeframe=timeframe)
    return df.to_dicts() if not df.is_empty() else []


@st.cache_data(ttl=CACHE_TTL_SECONDS)
def _cached_recent_signals(
    symbol: str,
    strength: str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    return load_recent_signals(
        _get_db_engine(),
        symbol=symbol,
        strength=strength,
        limit=limit,
    )


@st.cache_data(ttl=CACHE_TTL_SECONDS)
def _cached_comparison_returns(
    symbols: tuple[str, ...],
    timeframe: str,
) -> list[dict[str, Any]]:
    df = load_multi_symbol_returns(
        _get_db_engine(),
        symbols=list(symbols),
        timeframe=timeframe,
    )
    return df.to_dicts() if not df.is_empty() else []


@st.cache_data(ttl=INTRADAY_CACHE_TTL_SECONDS)
def _cached_intraday_alerts(
    symbol: str,
    alert_type: str,
    limit: int = 50,
) -> list[dict[str, Any]]:
    return load_intraday_alerts(
        _get_db_engine(),
        symbol=symbol,
        alert_type=alert_type,
        limit=limit,
    )


def _format_hose_status(pct_change: float | None, limit_pct: float = 6.5) -> str:
    """Annotate HOSE ceiling/floor sessions based on ±7% exchange band."""
    if pct_change is None:
        return "—"
    if pct_change >= limit_pct:
        return "🔥 TRẦN"
    if pct_change <= -limit_pct:
        return "❄️ SÀN"
    if pct_change > 0:
        return "🟢 Tăng"
    if pct_change < 0:
        return "🔴 Giảm"
    return "🟡 Tham chiếu"


def main() -> None:
    """Render the 3-tab HOSE Stock Data Pipeline Dashboard."""
    import polars as pl

    st.set_page_config(
        page_title="HOSE Stock Data Pipeline Dashboard",
        page_icon="📈",
        layout="wide",
    )

    symbols_cfg = load_symbols_config()
    hose_limit_alert = symbols_cfg.market.price_limit_pct - 0.5
    available_symbols = _cached_symbols()

    # ─── Sidebar Controls ────────────────────────────────────
    st.sidebar.header("⚙️ Tuỳ chọn sàn HOSE")
    default_idx = available_symbols.index("FPT") if "FPT" in available_symbols else 0
    selected_symbol = st.sidebar.selectbox(
        "Chọn mã cổ phiếu / chỉ số",
        options=available_symbols,
        index=default_idx,
    )
    selected_timeframe = st.sidebar.selectbox(
        "Khung thời gian",
        options=list(TIMEFRAME_DAYS.keys()),
        index=2,  # 6M default
    )

    st.sidebar.markdown("**Chỉ số overlay trên biểu đồ nến**")
    active_overlays: set[str] = set()
    if st.sidebar.checkbox("SMA 20", value=True):
        active_overlays.add("SMA 20")
    if st.sidebar.checkbox("SMA 50", value=True):
        active_overlays.add("SMA 50")
    if st.sidebar.checkbox("SMA 200", value=False):
        active_overlays.add("SMA 200")
    if st.sidebar.checkbox("Bollinger Bands (20, 2σ)", value=True):
        active_overlays.add("Bollinger Bands")

    st.sidebar.markdown("---")
    auto_refresh = st.sidebar.checkbox("Tự động làm mới (5 phút)", value=False)
    if auto_refresh:
        st.markdown(
            '<meta http-equiv="refresh" content="300">',
            unsafe_allow_html=True,
        )
    if st.sidebar.button("🔄 Làm mới dữ liệu ngay"):
        st.cache_data.clear()
        st.rerun()

    # ─── Header & Market KPI Bar ─────────────────────────────
    st.title("📈 HOSE Stock Data Pipeline & Alerting Dashboard")
    trading_date, index_rows, equity_rows = _cached_market_summary()

    if trading_date is None:
        st.info(
            "Chưa có dữ liệu Gold Layer trong PostgreSQL. "
            "Hãy kích hoạt DAG `daily_stock_pipeline` trên Airflow (http://localhost:8080) "
            "hoặc chạy thủ công `python -m ingestion.run_ingestion && "
            "python -m processing.run_silver && python -m processing.run_gold`."
        )
    else:
        st.caption(
            f"Phiên giao dịch gần nhất: **{trading_date}** (Giờ Việt Nam — Asia/Ho_Chi_Minh)"
        )
        if index_rows:
            cols = st.columns(max(len(index_rows), 2))
            for col, row in zip(cols, index_rows, strict=False):
                sym = str(row["symbol"])
                col.metric(
                    label=f"{sym} (KL: {format_volume(row.get('volume'))})",
                    value=format_price(row.get("close"), is_index=True),
                    delta=format_pct(row.get("pct_change")),
                )

    st.markdown("---")

    # ─── Main Tabs ───────────────────────────────────────────
    tab_chart, tab_alerts, tab_compare, tab_live = st.tabs(
        [
            "📈 Biểu đồ kỹ thuật HOSE",
            "🔔 Cảnh báo & Biến động phiên trước",
            "⚖️ So sánh hiệu suất (% Return)",
            "⚡ Live Intraday HOSE",
        ]
    )

    # Tab 1: Candlestick + Overlays + RSI + MACD
    with tab_chart:
        history_records = _cached_indicator_history(selected_symbol, selected_timeframe)
        if not history_records:
            st.warning(
                f"Chưa có dữ liệu lịch sử chỉ số cho mã **{selected_symbol}** "
                f"trong khung **{selected_timeframe}**."
            )
        else:
            history_df = pl.DataFrame(history_records).sort("timestamp")
            latest_row = history_records[-1]
            is_index = symbols_cfg.is_index(selected_symbol)

            kpi1, kpi2, kpi3, kpi4 = st.columns(4)
            kpi1.metric(
                label=f"Giá đóng cửa ({selected_symbol})",
                value=format_price(latest_row.get("close"), is_index=is_index),
                delta=format_pct(latest_row.get("pct_change")),
            )
            kpi2.metric(
                label="Khối lượng phiên gần nhất",
                value=format_volume(latest_row.get("volume")),
            )
            rsi_val = latest_row.get("rsi14")
            kpi3.metric(
                label="RSI (14)",
                value=f"{rsi_val:.1f}" if rsi_val is not None else "N/A",
            )
            vol_ratio = latest_row.get("volume_ratio")
            kpi4.metric(
                label="Volume Ratio (vs SMA20)",
                value=f"{vol_ratio:.2f}x" if vol_ratio is not None else "N/A",
            )

            fig = build_technical_chart(
                df=history_df,
                symbol=selected_symbol,
                overlays=active_overlays,
                is_index=is_index,
            )
            st.plotly_chart(fig, use_container_width=True)

    # Tab 2: Previous-Session Watchlist Movements & Recent Alerts
    with tab_alerts:
        st.subheader(
            f"📊 Biến động Watchlist HOSE phiên gần nhất ({trading_date or 'N/A'})"
        )
        if equity_rows:
            movement_table = [
                {
                    "Mã": row["symbol"],
                    "Đóng cửa": format_price(row.get("close")),
                    "% Thay đổi": format_pct(row.get("pct_change")),
                    "Trạng thái HOSE": _format_hose_status(
                        row.get("pct_change"), hose_limit_alert
                    ),
                    "Khối lượng": format_volume(row.get("volume")),
                    "RSI(14)": (
                        f"{row['rsi14']:.1f}" if row.get("rsi14") is not None else "N/A"
                    ),
                    "Vol Ratio": (
                        f"{row['volume_ratio']:.2f}x"
                        if row.get("volume_ratio") is not None
                        else "N/A"
                    ),
                }
                for row in sorted(
                    equity_rows,
                    key=lambda r: float(r.get("pct_change") or 0.0),
                    reverse=True,
                )
            ]
            st.dataframe(movement_table, use_container_width=True, hide_index=True)
        else:
            st.info("Chưa có dữ liệu biến động watchlist trong PostgreSQL.")

        st.markdown("---")
        st.subheader("🔔 10 Cảnh báo & Tín hiệu gần nhất")
        filter_col1, filter_col2 = st.columns(2)
        with filter_col1:
            alert_symbol = st.selectbox(
                "Lọc theo mã",
                options=["ALL", *available_symbols],
                index=0,
            )
        with filter_col2:
            alert_strength = st.selectbox(
                "Lọc theo mức độ",
                options=["ALL", "HIGH", "MEDIUM", "LOW"],
                index=0,
            )

        signals = _cached_recent_signals(alert_symbol, alert_strength, limit=10)
        if signals:
            signal_table = [
                {
                    "Thời gian": str(s["timestamp"])[:16],
                    "Mã": s["symbol"],
                    "Loại tín hiệu": s["signal_type"],
                    "Mức độ": s["signal_strength"],
                    "Giá": format_price(
                        s.get("close_price"),
                        is_index=symbols_cfg.is_index(str(s["symbol"])),
                    ),
                    "% Thay đổi": format_pct(s.get("pct_change")),
                    "Mô tả": s.get("description") or "",
                }
                for s in signals
            ]
            st.dataframe(signal_table, use_container_width=True, hide_index=True)
        else:
            st.info("Không có tín hiệu nào khớp điều kiện lọc hiện tại.")

    # Tab 3: Multi-Symbol Performance Comparison (% Return normalized to 0%)
    with tab_compare:
        st.subheader("⚖️ So sánh hiệu suất nhiều mã HOSE (% Return)")
        default_compare = [
            s
            for s in ["VNINDEX", "FPT", "VCB", "HPG", "MBB", "SSI"]
            if s in available_symbols
        ][:6]
        selected_compare = st.multiselect(
            "Chọn tối thiểu 2 mã (hỗ trợ 5+ mã cùng lúc, có thể kèm VNINDEX)",
            options=available_symbols,
            default=default_compare or available_symbols[:5],
        )

        if len(selected_compare) < 2:
            st.info("Hãy chọn ít nhất 2 mã để hiển thị biểu đồ so sánh hiệu suất.")
        else:
            compare_records = _cached_comparison_returns(
                tuple(selected_compare),
                selected_timeframe,
            )
            if not compare_records:
                st.warning("Chưa có đủ dữ liệu Gold cho các mã đã chọn.")
            else:
                compare_df = pl.DataFrame(compare_records)
                comp_fig = build_comparison_chart(compare_df)
                st.plotly_chart(comp_fig, use_container_width=True)

                summary_rows: list[dict[str, Any]] = []
                for (sym,), grp in compare_df.partition_by(
                    "symbol", as_dict=True
                ).items():
                    ordered = grp.sort("timestamp")
                    last_ret = float(ordered.get_column("return_pct")[-1])
                    last_close = float(ordered.get_column("close")[-1])
                    summary_rows.append(
                        {
                            "Mã": str(sym),
                            "Giá hiện tại": format_price(
                                last_close, is_index=symbols_cfg.is_index(str(sym))
                            ),
                            f"Hiệu suất ({selected_timeframe})": format_pct(last_ret),
                            "_sort": last_ret,
                        }
                    )
                summary_rows.sort(key=lambda r: float(r["_sort"]), reverse=True)
                for r in summary_rows:
                    r.pop("_sort", None)
                st.dataframe(summary_rows, use_container_width=True, hide_index=True)

    # Tab 4: Live Intraday HOSE Anomaly Feed
    with tab_live:
        st.subheader("⚡ Luồng cảnh báo giao dịch đáng chú ý trong phiên (HOSE)")
        is_open, session_label = get_hose_session_status()
        status_badge = "🟢" if is_open else "🔴"
        top_c1, top_c2 = st.columns([3, 1])
        with top_c1:
            st.markdown(
                f"**Trạng thái sàn HOSE (ICT):** {status_badge} {session_label}"
            )
        with top_c2:
            live_refresh = st.checkbox("Auto-refresh 60s", value=False)
            if live_refresh:
                st.markdown(
                    '<meta http-equiv="refresh" content="60">',
                    unsafe_allow_html=True,
                )

        alert_labels = {
            "ALL": "Tất cả loại cảnh báo",
            IntradayAlertType.WHALE_TRADE.value: "🐋 Lệnh Cá Mập (Big Trade)",
            IntradayAlertType.INTRADAY_VOL_SPIKE.value: "⚡ Đột biến KL 5 phút",
            IntradayAlertType.RAPID_PRICE_MOVE.value: "🚀 Biến động giá nhanh",
            IntradayAlertType.NEAR_CEILING_FLOOR.value: "🔥 Áp sát Trần/Sàn HOSE",
        }

        f_col1, f_col2 = st.columns(2)
        with f_col1:
            live_symbol = st.selectbox(
                "Lọc mã HOSE (Intraday)",
                options=["ALL", *symbols_cfg.equity_symbols],
                index=0,
            )
        with f_col2:
            live_type = st.selectbox(
                "Loại giao dịch bất thường",
                options=list(alert_labels.keys()),
                format_func=lambda k: alert_labels[k],
                index=0,
            )

        intraday_rows = _cached_intraday_alerts(live_symbol, live_type, limit=50)
        if intraday_rows:
            live_table = [
                {
                    "Thời gian": str(r["detected_at"])[:19],
                    "Mã": r["symbol"],
                    "Loại cảnh báo": alert_labels.get(
                        str(r["alert_type"]), str(r["alert_type"])
                    ),
                    "Giá": format_price(r.get("price")),
                    "% Thay đổi": format_pct(r.get("pct_change")),
                    "Khối lượng": format_volume(r.get("volume")),
                    "Giá trị (tỷ VNĐ)": (
                        f"{float(r['trade_value_vnd']) / 1_000_000_000.0:.2f}"
                        if r.get("trade_value_vnd") is not None
                        else "N/A"
                    ),
                    "Mức độ": r["severity"],
                    "Telegram": "✅" if r.get("sent_to_telegram") else "—",
                    "Chi tiết": r.get("message") or "",
                }
                for r in intraday_rows
            ]
            st.dataframe(live_table, use_container_width=True, hide_index=True)
        else:
            st.info(
                "Chưa có cảnh báo intraday nào trong bảng `intraday_alerts`. "
                "Để bật luồng theo dõi trong phiên HOSE, chạy: "
                "`docker compose --profile realtime up -d` hoặc "
                "`python -m realtime.hose_monitor --once --dry-run`."
            )


if __name__ == "__main__":
    main()
