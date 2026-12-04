from __future__ import annotations
from typing import Dict, List, Optional, Set, Tuple
import numpy as np
import pandas as pd
from config import DEFAULT_MIN_PRICE, INTRADAY_WEIGHTS, SCORE_LABELS, SWING_WEIGHTS, TZ
from data.bist_rules import is_at_ceiling
from data.corporate_actions import detect_unadjusted_split_anomaly
from indicators.technical import (
    atr, check_wick_health, compute_flow, ema,
    get_completed_daily_bars, is_session_in_progress, rsi
)
from risk.position import calculate_position_size
from strategy.planner import compute_smart_plan
from strategy.signals import build_swing_signals


def get_calibrated_label(score: float) -> Tuple[str, str]:
    for threshold, label, col in SCORE_LABELS:
        if score >= threshold:
            return label, col
    return "İZLEME / TEMKİNLİ", "#d97706"


def build_daily_summary_table(
    daily: Dict[str, pd.DataFrame],
    min_tl_m: float,
    min_atr: float,
    banned_set: Set[str],
    min_price: float = DEFAULT_MIN_PRICE,
) -> pd.DataFrame:
    rows = []
    now = pd.Timestamp.now(TZ)
    for t, d in daily.items():
        d_prev = get_completed_daily_bars(d, now)
        if len(d_prev) < 30:
            continue
        c = float(d_prev["Close"].iloc[-1])
        vol = float((d_prev["Close"] * d_prev["Volume"]).tail(20).mean() / 1e6)
        daily_atr_val = float(atr(d_prev).iloc[-1])
        a_pct = daily_atr_val / c * 100 if c > 0 else 0.0
        ema20 = float(ema(d_prev["Close"], 20).iloc[-1])
        up = c > ema20
        fp, cmf, acc, dist = compute_flow(d_prev, now)
        split_warn, split_msg = detect_unadjusted_split_anomaly(d_prev)
        is_banned = t in banned_set
        price_ok = c >= float(min_price)
        liq_ok = vol >= float(min_tl_m)
        atr_ok = a_pct >= float(min_atr)
        passed = bool((not is_banned) and price_ok and liq_ok and atr_ok and up and (not split_warn))
        rows.append({
            "Hisse": t,
            "Kapanış": c,
            "İşlem (M TL)": vol,
            "Hareket %": a_pct,
            "DailyATR": daily_atr_val,
            "ParaP": fp,
            "CMF": cmf,
            "Alım günü": acc,
            "Satım günü": dist,
            "Tedbirli": is_banned,
            "FiyatAltı": not price_ok,
            "LikiditeYetersiz": not liq_ok,
            "ATRYetersiz": not atr_ok,
            "TrendAltı": not up,
            "SplitWarn": split_warn,
            "SplitMsg": split_msg,
            "Geçti": passed,
        })
    return pd.DataFrame(rows)


def evaluate_single_stock_guards(
    ticker: str,
    d1d: pd.DataFrame,
    banned_set: Set[str],
    min_tl_m: float,
    min_atr: float,
    min_price: float = DEFAULT_MIN_PRICE,
) -> List[dict]:
    """Tekil analiz kartında gösterilecek tedbir, likidite, ATR, fiyat tabanı ve bölünme kontrollerini üretir."""
    now = pd.Timestamp.now(TZ)
    d_comp = get_completed_daily_bars(d1d, now)
    if d_comp.empty:
        d_comp = d1d
    guards: List[dict] = []

    is_banned = ticker in banned_set
    guards.append({
        "name": "Tedbir / Yasaklı Liste",
        "ok": not is_banned,
        "detail": "Kullanıcı tedbir listesinde yer alıyor!" if is_banned else "Tedbir listesinde değil",
    })

    if d_comp is not None and not d_comp.empty:
        c = float(d_comp["Close"].iloc[-1])
        guards.append({
            "name": f"Fiyat Tabanı (>= {min_price:.2f} TL)",
            "ok": c >= min_price,
            "detail": f"Son kapanış {c:.2f} TL",
        })
        if len(d_comp) >= 20:
            vol_m = float((d_comp["Close"] * d_comp["Volume"]).tail(20).mean() / 1e6)
            guards.append({
                "name": f"Likidite (>= {min_tl_m:.0f}M TL)",
                "ok": vol_m >= min_tl_m,
                "detail": f"20G Ort. İşlem: {vol_m:.1f}M TL",
            })
        else:
            guards.append({
                "name": f"Likidite (>= {min_tl_m:.0f}M TL)",
                "ok": False,
                "detail": f"Yetersiz veri ({len(d_comp)} gün < 20)",
            })
        if len(d_comp) >= 14:
            a_val = float(atr(d_comp).iloc[-1])
            a_pct = (a_val / c * 100.0) if c > 0 else 0.0
            guards.append({
                "name": f"Volatilite / ATR% (>= %{min_atr:.1f})",
                "ok": a_pct >= min_atr,
                "detail": f"Günlük ATR: %{a_pct:.2f}",
            })
        else:
            guards.append({
                "name": f"Volatilite / ATR% (>= %{min_atr:.1f})",
                "ok": False,
                "detail": f"Yetersiz veri ({len(d_comp)} gün < 14)",
            })
        split_warn, split_msg = detect_unadjusted_split_anomaly(d_comp)
        guards.append({
            "name": "Bölünme / Bedelsiz Düzeltmesi",
            "ok": not split_warn,
            "detail": split_msg if split_warn else "Anomali tespit edilmedi",
        })
    return guards


def inspect_limited_bars(d1d: pd.DataFrame) -> dict:
    """80 günden az verisi olan (ör. yeni halka arz) hisselerde hangi kriterlerin hesaplanamadığını özetler."""
    n = len(d1d) if d1d is not None else 0
    computable = []
    missing = []
    if n >= 2:
        computable.append("Son fiyat ve günlük değişim")
    if n >= 14:
        computable.append("RSI(14) ve ATR(14)")
    else:
        missing.append("RSI(14) ve ATR(14) (en az 14 gün gerekli)")
    if n >= 20:
        computable.append("EMA(20) ve 20G hacim ortalaması")
    else:
        missing.append("EMA(20) ve RVOL (en az 21 gün gerekli)")
    if n >= 50:
        computable.append("EMA(50) orta vadeli trend")
    else:
        missing.append("EMA(50) trend kontrolü (en az 50 gün gerekli)")
    if n >= 64:
        computable.append("63 günlük endekse göre göreceli güç")
    else:
        missing.append("63 günlük göreceli güç (en az 64 gün gerekli)")
    if n < 80:
        missing.append("Tam Swing puanlaması (en az 80 gün gerekli)")
    return {"bar_count": n, "computable": computable, "missing": missing}


def apply_live_price(df: pd.DataFrame, live_price: Optional[float]) -> pd.DataFrame:
    if df is None or df.empty or live_price is None or live_price <= 0:
        return df
    out = df.copy()
    idx = out.index[-1]
    out.loc[idx, "Close"] = float(live_price)
    if live_price > float(out.loc[idx, "High"]):
        out.loc[idx, "High"] = float(live_price)
    if live_price < float(out.loc[idx, "Low"]):
        out.loc[idx, "Low"] = float(live_price)
    return out


def analyze_stock_intraday(
    t: str,
    d15: pd.DataFrame,
    d1d: pd.DataFrame,
    params: dict,
    daily_atr: float,
    live_price: Optional[float] = None,
    price_source: str = "Piyasa Verisi",
    updated_at: Optional[str] = None,
    benchmark: Optional[pd.DataFrame] = None,
    regime: Optional[pd.DataFrame] = None,
) -> Optional[dict]:
    now = pd.Timestamp.now(TZ)
    is_live = live_price is not None and live_price > 0
    d = apply_live_price(d15, live_price) if is_live else d15.copy()
    d["day"] = d.index.date
    last_day = d["day"].iloc[-1]
    tp = (d["High"] + d["Low"] + d["Close"]) / 3
    d["vwap"] = (tp * d["Volume"]).groupby(d["day"]).cumsum() / d.groupby("day")["Volume"].cumsum()
    d["cumv"] = d.groupby("day")["Volume"].cumsum()
    d["ema9"], d["ema20"] = ema(d["Close"], 9), ema(d["Close"], 20)
    d["rsi"] = rsi(d["Close"])

    today, prev = d[d["day"] == last_day], d[d["day"] < last_day]
    if prev.empty or today.empty:
        return None

    n = len(today)
    pc = [g["cumv"].iloc[n - 1] for _, g in prev.groupby("day") if len(g) >= n]
    rvol = float(today["cumv"].iloc[-1] / np.mean(pc)) if pc and np.mean(pc) > 0 else np.nan
    prev_close = float(prev["Close"].iloc[-1])
    entry = float(d["Close"].iloc[-1])
    chg = (entry / prev_close - 1) * 100
    r = d.iloc[-1]
    wick_ok, _ = check_wick_health(r)
    ceiling_blocked = is_at_ceiling(entry, prev_close)

    d1d_comp = get_completed_daily_bars(d1d, now)
    if d1d_comp.empty:
        d1d_comp = d1d
    bench_comp = get_completed_daily_bars(benchmark, now) if benchmark is not None and not benchmark.empty else None

    if bench_comp is None or bench_comp.empty or regime is None or regime.empty:
        daily_regime = pd.DataFrame({"breadth": np.nan, "regime_ok": False}, index=d1d_comp.index)
    else:
        daily_regime = regime
    daily_context = build_swing_signals(
        d1d_comp,
        benchmark=bench_comp,
        regime=daily_regime,
        min_rvol=float(params.get("rvol", 1.1)),
        chg_lo=float(params.get("chg_lo", -1.0)),
        chg_hi=float(params.get("chg_hi", 6.5)),
        rsi_lo=float(params.get("rsi_lo", 50.0)),
        rsi_hi=float(params.get("rsi_hi", 68.0)),
    ).iloc[-1]
    rs_value = daily_context["relative_strength_63"]
    checks = [
        (f"Fiyat gün içi VWAP ({r['vwap']:.2f} TL) üzerinde", bool(r["Close"] > r["vwap"])),
        ("Kısa vadeli trend yukarı (EMA9 > EMA20)", bool(r["ema9"] > r["ema20"] and r["Close"] > r["ema20"])),
        (f"Günlük değişim hedef bantta (%{chg:+.1f})", bool(params["chg_lo"] <= chg <= params["chg_hi"])),
        (f"Momentum dengeli (RSI {r['rsi']:.0f})", bool(params["rsi_lo"] <= r["rsi"] <= params["rsi_hi"])),
        (f"Göreceli hacim yeterli (RVOL {rvol:.2f}x)", bool(rvol >= params["rvol"])),
        ("Üst fitil satış baskısı sınırlı", wick_ok),
        (f"63 günlük XU100'e göre göreceli güç ({rs_value:.1f} puan)", bool(daily_context["check_relative_strength"])),
        ("XU100 + piyasa genişliği rejimi uygun", bool(daily_context["regime_ok"])),
        ("Hisse tavan fiyatta değil", not ceiling_blocked),
    ]

    raw_support = max(min(float(r["vwap"]), float(r["ema20"])), float(today["Low"].min()))
    puan = sum(ok for _, ok in checks)
    toplam = len(checks)
    tek = puan / toplam * 100

    plan = compute_smart_plan(entry, raw_support, daily_atr, None, tek, is_swing=False, prev_close=prev_close)
    pos = calculate_position_size(
        plan.entry, plan.stop, plan.target1, params["capital"], params["risk_pct"],
        commission_rate=params["comm"], bsmv_rate=params["bsmv"], slippage_rate=params["slip"],
    )
    fp, _, _, _ = compute_flow(d1d_comp, now)
    para_score = fp / 3 * 100
    genel = INTRADAY_WEIGHTS["tek"] * tek + INTRADAY_WEIGHTS["para"] * para_score

    return {
        "Hisse": t, "Fiyat": plan.entry, "Değişim": chg, "Kontroller": checks,
        "Puan": puan, "Toplam": toplam, "Tek": tek, "Para": para_score, "Temel": None, "Genel": genel,
        "Stop": plan.stop, "Risk": plan.risk_per_share, "Hedef1": plan.target1, "Hedef2": plan.target2,
        "Pos": pos, "IsWide": plan.is_wide, "PlanValid": plan.is_valid, "PlanNote": plan.plan_note, "BandClamped": plan.band_clamped,
        "IsLive": is_live, "PriceSource": price_source, "UpdatedAt": updated_at or d.index[-1].strftime("%d.%m %H:%M"),
        "RVOL": rvol, "RegimeOk": bool(daily_context["regime_ok"]),
    }


def analyze_stock_swing(
    t: str,
    d1d: pd.DataFrame,
    params: dict,
    daily_atr: float,
    temel_puan: Optional[int] = None,
    live_price: Optional[float] = None,
    price_source: str = "Piyasa Verisi",
    updated_at: Optional[str] = None,
    benchmark: Optional[pd.DataFrame] = None,
    regime: Optional[pd.DataFrame] = None,
    now: Optional[pd.Timestamp] = None,
) -> Optional[dict]:
    now = now or pd.Timestamp.now(TZ)
    d_comp = get_completed_daily_bars(d1d, now)
    if len(d_comp) < 80:
        return None

    bench_comp = get_completed_daily_bars(benchmark, now) if benchmark is not None and not benchmark.empty else None
    is_live = live_price is not None and live_price > 0

    # Canlı swing modunda endeks + breadth rejimi zorunludur; XU100 verisi yoksa sinyal uygun sayılmaz.
    if bench_comp is None or bench_comp.empty or regime is None or regime.empty:
        eff_regime = pd.DataFrame({"breadth": np.nan, "regime_ok": False}, index=d_comp.index)
    else:
        eff_regime = regime

    rvol_thr = float(params.get("rvol", 1.1))
    chg_lo = float(params.get("chg_lo", -1.0))
    chg_hi = float(params.get("chg_hi", 6.5))
    rsi_lo = float(params.get("rsi_lo", 50.0))
    rsi_hi = float(params.get("rsi_hi", 68.0))

    # Göstergeler ve RVOL her zaman tamamlanmış mumlar üzerinden hesaplanır;
    # manuel/canlı fiyat yalnızca referans fiyat, değişim ve plan için kullanılır.
    sig = build_swing_signals(
        d_comp,
        benchmark=bench_comp,
        regime=eff_regime,
        min_rvol=rvol_thr,
        chg_lo=chg_lo,
        chg_hi=chg_hi,
        rsi_lo=rsi_lo,
        rsi_hi=rsi_hi,
    )
    r = sig.iloc[-1]
    prev = sig.iloc[-2]

    if is_live:
        entry = float(live_price)
        # Seans açıksa bugünün canlı fiyatı son tamamlanmış kapanışa göre değişim gösterir
        ref_prev = float(r["Close"]) if is_session_in_progress(now) else float(prev["Close"])
        chg = (entry / ref_prev - 1.0) * 100.0 if ref_prev > 0 else float(r["daily_change_pct"])
        prev_close = ref_prev
        change_ok = bool(chg_lo <= chg <= chg_hi)
    else:
        entry = float(r["Close"])
        prev_close = float(prev["Close"])
        chg = float(r["daily_change_pct"])
        change_ok = bool(r["check_change"])

    check_defs = [
        ("Orta/uzun vade trend yukarı (Fiyat > EMA20 > EMA50)", bool(r["check_trend"])),
        (f"Momentum dengeli (RSI {r['rsi']:.0f} • hedef {rsi_lo:.0f}-{rsi_hi:.0f})", bool(r["check_momentum"])),
        (f"Önceki 20G ort. göre hacim ({r['rvol']:.2f}x • min {rvol_thr:.1f}x)", bool(r["check_volume"])),
        (f"Fiyat aşırı primli değil (%{chg:+.1f} • hedef %{chg_lo:+.1f}..%{chg_hi:+.1f})", change_ok),
        ("Tamamlanmış mumda üst fitil baskısı yok", bool(r["check_wick"])),
        (f"63 günlük endekse göre göreceli güç ({r['relative_strength_63']:.1f} puan)", bool(r["check_relative_strength"])),
        (f"Piyasa rejimi uygun (breadth {r['breadth']:.0%})" if pd.notna(r["breadth"]) else "Piyasa rejimi uygun", bool(r["regime_ok"])),
    ]
    puan = sum(ok for _, ok in check_defs)
    toplam = len(check_defs)
    tek = puan / toplam * 100
    raw_support = float(r["support"])
    daily_atr_val = float(r["atr"])

    plan = compute_smart_plan(entry, raw_support, daily_atr_val, temel_puan, tek, is_swing=True, prev_close=prev_close)
    pos = calculate_position_size(
        plan.entry, plan.stop, plan.target1, params["capital"], params["risk_pct"],
        commission_rate=params["comm"], bsmv_rate=params["bsmv"], slippage_rate=params["slip"],
    )
    fp, _, _, _ = compute_flow(d_comp, now)
    para_score = fp / 3 * 100

    parts = {"tek": tek, "para": para_score}
    if temel_puan is not None:
        parts["temel"] = float(temel_puan)
    tot_w = sum(SWING_WEIGHTS[k] for k in parts)
    genel = sum(SWING_WEIGHTS[k] * v for k, v in parts.items()) / tot_w

    return {
        "Hisse": t, "Fiyat": plan.entry, "Değişim": chg, "Kontroller": check_defs,
        "Puan": puan, "Toplam": toplam, "Tek": tek, "Para": para_score, "Temel": temel_puan, "Genel": genel,
        "Stop": plan.stop, "Risk": plan.risk_per_share, "Hedef1": plan.target1, "Hedef2": plan.target2,
        "Pos": pos, "IsWide": plan.is_wide, "PlanValid": plan.is_valid, "PlanNote": plan.plan_note, "BandClamped": plan.band_clamped,
        "IsLive": is_live, "PriceSource": price_source, "UpdatedAt": updated_at or d_comp.index[-1].strftime("%d.%m.%Y %H:%M"),
        "RVOL": float(r["rvol"]), "RegimeOk": bool(r["regime_ok"]),
    }
