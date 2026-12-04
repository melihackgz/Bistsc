from __future__ import annotations
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from indicators.technical import ema


def build_signal_candlestick_chart(
    df: pd.DataFrame,
    ticker: str,
    entry: float,
    stop: float,
    target1: float,
    target2: float,
    is_intraday: bool = False,
) -> go.Figure:
    sub = df.tail(80).copy()
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.05,
        row_heights=[0.74, 0.26],
    )

    fig.add_trace(
        go.Candlestick(
            x=sub.index,
            open=sub["Open"],
            high=sub["High"],
            low=sub["Low"],
            close=sub["Close"],
            name=ticker,
            increasing_line_color="#0F766E",
            decreasing_line_color="#DC2626",
        ),
        row=1,
        col=1,
    )

    if is_intraday:
        sub["day"] = sub.index.date
        tp = (sub["High"] + sub["Low"] + sub["Close"]) / 3
        vwap = (tp * sub["Volume"]).groupby(sub["day"]).cumsum() / sub.groupby("day")["Volume"].cumsum()
        fig.add_trace(go.Scatter(x=sub.index, y=vwap, mode="lines", name="VWAP", line=dict(color="#7C3AED", width=1.6)), row=1, col=1)
        fig.add_trace(go.Scatter(x=sub.index, y=ema(sub["Close"], 20), mode="lines", name="EMA 20", line=dict(color="#0284C7", width=1.4)), row=1, col=1)
    else:
        fig.add_trace(go.Scatter(x=sub.index, y=ema(sub["Close"], 20), mode="lines", name="EMA 20", line=dict(color="#0284C7", width=1.5)), row=1, col=1)
        fig.add_trace(go.Scatter(x=sub.index, y=ema(sub["Close"], 50), mode="lines", name="EMA 50", line=dict(color="#D97706", width=1.5)), row=1, col=1)

    for lvl, lbl, col in [
        (entry, f"Referans: {entry:.2f}", "#2563EB"),
        (stop, f"Stop: {stop:.2f}", "#DC2626"),
        (target1, f"T1: {target1:.2f}", "#15803D"),
        (target2, f"T2: {target2:.2f}", "#0F766E"),
    ]:
        fig.add_hline(y=lvl, line_dash="dash", line_color=col, annotation_text=lbl, annotation_position="top left", row=1, col=1)

    vol_colors = ["#0F766E" if c >= o else "#DC2626" for c, o in zip(sub["Close"], sub["Open"])]
    fig.add_trace(go.Bar(x=sub.index, y=sub["Volume"], name="Hacim", marker_color=vol_colors, opacity=0.72), row=2, col=1)

    horizon = "15 Dk Grafik" if is_intraday else "Günlük Grafik"
    fig.update_layout(
        title=dict(text=f"{ticker} • {horizon} (Son {len(sub)} Mum)", font=dict(size=14)),
        height=440,
        margin=dict(l=12, r=12, t=42, b=16),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        xaxis_rangeslider_visible=False,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    fig.update_yaxes(title_text="Fiyat (TL)", row=1, col=1, gridcolor="rgba(148,163,184,0.18)")
    fig.update_yaxes(title_text="Hacim", row=2, col=1, gridcolor="rgba(148,163,184,0.18)")
    fig.update_xaxes(title_text="Tarih", row=2, col=1, gridcolor="rgba(148,163,184,0.15)")
    return fig
