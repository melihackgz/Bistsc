"""Ortak, vektörel swing sinyal motoru."""
from __future__ import annotations
import numpy as np
import pandas as pd
from config import TZ
from indicators.technical import atr, ema, get_completed_daily_bars, rsi


def build_market_regime(
    xu100: pd.DataFrame | None,
    universe: dict[str, pd.DataFrame],
    min_breadth: float = 0.50,
    now: pd.Timestamp | None = None,
) -> pd.DataFrame:
    """XU100 EMA50 filtresi ve evrenin EMA50 üstü payı; seans içinde yalnızca tamamlanmış günlük mumları kullanır."""
    now = now or pd.Timestamp.now(TZ)
    xu_completed = get_completed_daily_bars(xu100, now)
    if xu_completed is None or xu_completed.empty:
        return pd.DataFrame(columns=["index_ok", "breadth", "regime_ok"])
    idx = xu_completed.index
    xclose = pd.to_numeric(xu_completed["Close"], errors="coerce")
    index_ok = xclose >= ema(xclose, 50) * 0.99
    above = []
    for frame in universe.values():
        comp = get_completed_daily_bars(frame, now)
        if comp is None or comp.empty:
            continue
        close = pd.to_numeric(comp["Close"], errors="coerce")
        flag = close >= ema(close, 50)
        above.append(flag.reindex(idx))
    breadth = pd.concat(above, axis=1).mean(axis=1) if above else pd.Series(np.nan, index=idx)
    regime_ok = index_ok & (breadth >= min_breadth)
    return pd.DataFrame({"index_ok": index_ok, "breadth": breadth, "regime_ok": regime_ok}, index=idx)


def build_swing_signals(
    df: pd.DataFrame,
    benchmark: pd.DataFrame | None = None,
    regime: pd.DataFrame | None = None,
    min_relative_strength: float = 0.0,
    min_rvol: float = 1.1,
    chg_lo: float = -1.0,
    chg_hi: float = 6.5,
    rsi_lo: float = 50.0,
    rsi_hi: float = 68.0,
) -> pd.DataFrame:
    """Günlük swing kontrollerini bütün satırlarda vektörel üretir.

    - RVOL bugünü içermeyen önceki 20 günlük hacim ortalamasına göre hesaplanır.
    - Filtre profili eşikleri (RVOL, değişim bandı, RSI bandı) parametre olarak uygulanır.
    - 'Hisse tavan fiyatta değil' kontrolü chg_hi <= 7% iken işlevsiz olduğundan kaldırılmıştır (7 kriter).
    """
    if df is None or df.empty:
        return pd.DataFrame(index=getattr(df, "index", None))
    out = df.copy()
    close = pd.to_numeric(out["Close"], errors="coerce")
    out["ema20"] = ema(close, 20)
    out["ema50"] = ema(close, 50)
    out["rsi"] = rsi(close)
    # Bugünü içermeyen önceki 20 günlük hacim ortalaması
    out["vol20"] = out["Volume"].shift(1).rolling(20).mean()
    out["atr"] = atr(out)
    out["tl_vol"] = (close * out["Volume"]).rolling(20).mean() / 1e6
    out["recent_low5"] = out["Low"].rolling(5).min()
    out["rvol"] = out["Volume"] / out["vol20"].replace(0, np.nan)
    out["ret63"] = close.pct_change(63)
    if benchmark is not None and not benchmark.empty:
        bret = pd.to_numeric(benchmark["Close"], errors="coerce").pct_change(63).reindex(out.index).ffill()
        out["relative_strength_63"] = (out["ret63"] - bret) * 100.0
    else:
        out["relative_strength_63"] = np.nan

    rs_ok = (
        out["relative_strength_63"].ge(min_relative_strength)
        if benchmark is not None and not benchmark.empty
        else pd.Series(True, index=out.index)
    )
    bar_range = (out["High"] - out["Low"]).replace(0, np.nan)
    upper_wick = out["High"] - np.maximum(out["Open"], out["Close"])
    wick = (upper_wick / bar_range).le(0.45) | bar_range.isna()

    out["check_trend"] = (close > out["ema20"]) & (out["ema20"] > out["ema50"])
    out["check_momentum"] = out["rsi"].between(rsi_lo, rsi_hi, inclusive="both")
    out["check_volume"] = out["rvol"] >= min_rvol
    out["check_wick"] = wick
    out["check_relative_strength"] = rs_ok

    prev_close = close.shift(1)
    daily_change = (close / prev_close - 1.0) * 100.0
    out["daily_change_pct"] = daily_change
    out["check_change"] = daily_change.between(chg_lo, chg_hi, inclusive="both")

    if regime is not None and not regime.empty:
        out["breadth"] = regime["breadth"].reindex(out.index).ffill()
        out["regime_ok"] = regime["regime_ok"].reindex(out.index).fillna(False).astype(bool)
    else:
        out["breadth"] = np.nan
        out["regime_ok"] = True

    checks = [
        "check_trend",
        "check_momentum",
        "check_volume",
        "check_wick",
        "check_relative_strength",
        "regime_ok",
        "check_change",
    ]
    out["score"] = out[checks].fillna(False).astype(int).sum(axis=1)
    out["signal"] = out[checks].fillna(False).all(axis=1) & out["atr"].gt(0)
    out["support"] = np.maximum(out["ema20"], out["recent_low5"])
    return out
