"""Interactive Plotly chart builders for HOSE technical analysis and comparison."""

import plotly.graph_objects as go
import polars as pl
from plotly.subplots import make_subplots

HOSE_UP_COLOR: str = "#16a34a"
HOSE_DOWN_COLOR: str = "#dc2626"


def build_technical_chart(
    df: pl.DataFrame,
    symbol: str,
    overlays: set[str] | None = None,
    is_index: bool = False,
) -> go.Figure:
    """Build 3-panel synchronized Plotly chart: Candlestick + Overlays, RSI 14, MACD."""
    active_overlays = overlays if overlays is not None else {"SMA 20", "SMA 50"}
    timestamps = df.get_column("timestamp").to_list()

    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.04,
        row_heights=[0.56, 0.22, 0.22],
        subplot_titles=(
            f"{symbol} — Biểu đồ nến & Chỉ số kỹ thuật",
            "RSI (14)",
            "MACD (12, 26, 9)",
        ),
    )

    # Row 1: Candlestick
    fig.add_trace(
        go.Candlestick(
            x=timestamps,
            open=df.get_column("open").to_list(),
            high=df.get_column("high").to_list(),
            low=df.get_column("low").to_list(),
            close=df.get_column("close").to_list(),
            name=symbol,
            increasing_line_color=HOSE_UP_COLOR,
            decreasing_line_color=HOSE_DOWN_COLOR,
        ),
        row=1,
        col=1,
    )

    # Row 1 Overlays: SMA 20 / 50 / 200
    sma_styles = [
        ("SMA 20", "sma20", "#2563eb"),
        ("SMA 50", "sma50", "#f59e0b"),
        ("SMA 200", "sma200", "#7c3aed"),
    ]
    for label, col, color in sma_styles:
        if label in active_overlays and col in df.columns:
            fig.add_trace(
                go.Scatter(
                    x=timestamps,
                    y=df.get_column(col).to_list(),
                    mode="lines",
                    name=label,
                    line={"color": color, "width": 1.6},
                ),
                row=1,
                col=1,
            )

    # Row 1 Overlay: Bollinger Bands (shaded region)
    if "Bollinger Bands" in active_overlays and {"bb_upper", "bb_lower"}.issubset(
        set(df.columns)
    ):
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=df.get_column("bb_upper").to_list(),
                mode="lines",
                name="BB Upper",
                line={"color": "rgba(100, 116, 139, 0.6)", "dash": "dot", "width": 1.1},
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=df.get_column("bb_lower").to_list(),
                mode="lines",
                name="BB Lower",
                line={"color": "rgba(100, 116, 139, 0.6)", "dash": "dot", "width": 1.1},
                fill="tonexty",
                fillcolor="rgba(148, 163, 184, 0.14)",
            ),
            row=1,
            col=1,
        )

    # Row 2: RSI 14 with 30 / 70 reference lines
    if "rsi14" in df.columns:
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=df.get_column("rsi14").to_list(),
                mode="lines",
                name="RSI 14",
                line={"color": "#0284c7", "width": 1.7},
            ),
            row=2,
            col=1,
        )
        fig.add_hline(
            y=70,
            line_dash="dash",
            line_color=HOSE_DOWN_COLOR,
            opacity=0.7,
            row=2,
            col=1,
        )
        fig.add_hline(
            y=30, line_dash="dash", line_color=HOSE_UP_COLOR, opacity=0.7, row=2, col=1
        )
        fig.update_yaxes(range=[0, 100], title_text="RSI", row=2, col=1)

    # Row 3: MACD line, signal line, and green/red histogram
    if {"macd", "macd_signal", "macd_hist"}.issubset(set(df.columns)):
        hist_vals = df.get_column("macd_hist").to_list()
        hist_colors = [
            HOSE_UP_COLOR if (v is not None and v >= 0) else HOSE_DOWN_COLOR
            for v in hist_vals
        ]
        fig.add_trace(
            go.Bar(
                x=timestamps,
                y=hist_vals,
                name="MACD Hist",
                marker_color=hist_colors,
                opacity=0.65,
            ),
            row=3,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=df.get_column("macd").to_list(),
                mode="lines",
                name="MACD",
                line={"color": "#2563eb", "width": 1.5},
            ),
            row=3,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=df.get_column("macd_signal").to_list(),
                mode="lines",
                name="Signal",
                line={"color": "#ea580c", "width": 1.5},
            ),
            row=3,
            col=1,
        )
        fig.update_yaxes(title_text="MACD", row=3, col=1)

    price_tickformat = ",.2f" if is_index else ",.0f"
    price_title = "Điểm số" if is_index else "Giá (VNĐ)"
    fig.update_yaxes(title_text=price_title, tickformat=price_tickformat, row=1, col=1)
    fig.update_layout(
        height=820,
        xaxis_rangeslider_visible=False,
        hovermode="x unified",
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0.0},
        margin={"l": 60, "r": 25, "t": 65, "b": 35},
    )
    return fig


def build_comparison_chart(returns_df: pl.DataFrame) -> go.Figure:
    """Build multi-symbol % return comparison line chart normalized to 0% at start."""
    fig = go.Figure()
    for (sym,), group in returns_df.partition_by("symbol", as_dict=True).items():
        ordered = group.sort("timestamp")
        is_benchmark = str(sym).upper() in {"VNINDEX", "VN30"}
        fig.add_trace(
            go.Scatter(
                x=ordered.get_column("timestamp").to_list(),
                y=ordered.get_column("return_pct").to_list(),
                mode="lines",
                name=str(sym),
                line={
                    "width": 2.6 if is_benchmark else 1.8,
                    "dash": "dash" if is_benchmark else "solid",
                },
            )
        )

    fig.add_hline(y=0.0, line_dash="dot", line_color="#64748b", opacity=0.8)
    fig.update_layout(
        title="So sánh hiệu suất tích luỹ (% Return chuẩn hoá về 0% từ ngày đầu)",
        xaxis_title="Thời gian",
        yaxis_title="% Return",
        yaxis_ticksuffix="%",
        hovermode="x unified",
        height=520,
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0.0},
        margin={"l": 60, "r": 25, "t": 65, "b": 40},
    )
    return fig
