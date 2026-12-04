from __future__ import annotations
from collections import Counter
from typing import Dict, List
import pandas as pd
from config import MAX_OPEN_POSITIONS, MAX_TOTAL_RISK_PCT
from indicators.technical import ema
from risk.exit_rules import replay_position_history


def _fmt_tl(x: float) -> str:
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def evaluate_portfolio_risk(
    open_trades: pd.DataFrame,
    capital: float,
    sector_map: Dict[str, str],
    max_open_positions: int = MAX_OPEN_POSITIONS,
    max_total_risk_pct: float = MAX_TOTAL_RISK_PCT,
) -> dict:
    if open_trades is None or open_trades.empty:
        return {"open_count": 0, "total_risk_tl": 0.0, "total_risk_pct": 0.0, "warnings": [], "can_open_new": True}

    warnings: List[str] = []
    open_count = len(open_trades)
    stop_col = "dynamic_stop" if "dynamic_stop" in open_trades.columns else "stop"
    lot_col = "remaining_lot" if "remaining_lot" in open_trades.columns else "lot"
    total_risk_tl = float(((open_trades["entry"] - open_trades[stop_col]).clip(lower=0) * open_trades[lot_col]).sum())
    total_risk_pct = (total_risk_tl / max(capital, 1.0)) * 100.0

    if open_count >= max_open_positions:
        warnings.append(f"Maksimum eş zamanlı pozisyon sınırına ({max_open_positions}) ulaşıldı.")
    if total_risk_pct >= max_total_risk_pct:
        warnings.append(f"Portföy toplam açık stop riski (%{total_risk_pct:.2f}) üst sınırı (%{max_total_risk_pct:.1f}) aştı.")

    sectors = [sector_map.get(t, "") for t in open_trades["ticker"] if sector_map.get(t)]
    for sec, cnt in Counter(sectors).items():
        if cnt >= 2:
            warnings.append(f"Sektör yoğunlaşması: '{sec}' sektöründe {cnt} açık pozisyon mevcut.")

    return {
        "open_count": open_count,
        "total_risk_tl": round(total_risk_tl, 2),
        "total_risk_pct": round(total_risk_pct, 2),
        "warnings": warnings,
        "can_open_new": (open_count < max_open_positions) and (total_risk_pct < max_total_risk_pct),
    }


def evaluate_open_positions(
    open_df: pd.DataFrame,
    daily_stocks: Dict[str, pd.DataFrame],
    live_prices: Dict[str, float],
    params: dict,
) -> tuple[pd.DataFrame, list[dict]]:
    """Açık pozisyonları kaydın kendi moduna göre değerlendirir ve dinamik stop hesaplar."""
    if open_df is None or open_df.empty:
        return open_df, []

    enriched = open_df.copy()
    dyn_stops = []
    live_rows = []
    cost_buffer = 2 * (params["comm"] * (1 + params["bsmv"]) + params["slip"])

    for _, row in open_df.iterrows():
        tk = row["ticker"]
        row_mode = str(row.get("mode") or "")
        is_swing_pos = ("Swing" in row_mode) or ("Birkaç Günlük" in row_mode) or (not row_mode)

        has_price = bool(live_prices.get(tk)) or (tk in daily_stocks and not daily_stocks[tk].empty)
        cur_p = live_prices.get(tk) or (
            float(daily_stocks[tk]["Close"].iloc[-1])
            if tk in daily_stocks and not daily_stocks[tk].empty
            else None
        )
        unrealized = round((cur_p - float(row["entry"])) * int(row["remaining_lot"]), 2) if cur_p is not None else None

        dynamic_stop = float(row["stop"])
        if bool(row["partial_t1_taken"]) and is_swing_pos:
            dynamic_stop = max(dynamic_stop, round(float(row["entry"]) * (1 + cost_buffer), 2))

        alert_txt = "Normal"
        if not has_price:
            alert_txt = "Veri yok (güncel fiyat alınamadı)"
        elif is_swing_pos:
            hist = daily_stocks.get(tk, pd.DataFrame()).copy()
            if not hist.empty:
                hist["ema20"] = ema(hist["Close"], 20)
                created = pd.Timestamp(row["created_at"])
                if hist.index.tz is not None and created.tzinfo is None:
                    created = created.tz_localize(hist.index.tz)
                hist = hist[hist.index > created]
                state_exit, exit_actions = replay_position_history(
                    float(row["entry"]),
                    float(row["stop"]),
                    float(row["target1"]),
                    int(row["remaining_lot"]),
                    hist,
                    already_partial=bool(row["partial_t1_taken"]),
                    cost_buffer=cost_buffer,
                )
                dynamic_stop = float(state_exit["stop"])
                if state_exit.get("closed"):
                    alert_txt = f"🛑 {exit_actions[-1]['reason']} tetiklendi; işlem günlüğünde kapatmayı kaydedin."
                elif any(a["type"] == "PARTIAL" for a in exit_actions) and not bool(row["partial_t1_taken"]):
                    alert_txt = "🎯 T1 (%33 kısmi satış) seviyesi tetiklendi; gerçekleşen satışı günlüğe kaydedin."
                elif cur_p is not None and cur_p <= dynamic_stop:
                    alert_txt = "🛑 Stop seviyesi aşıldı."
                elif cur_p is not None and cur_p >= float(row["target2"]):
                    alert_txt = "🎯 2. hedef seviyesi görüldü."
        else:
            # Gün içi pozisyonlara Swing çıkış kuralı (EMA20 / 5-15 gün zaman stopu) uygulanmaz.
            if cur_p is not None and cur_p <= dynamic_stop:
                alert_txt = "🛑 Gün içi stop seviyesi aşıldı."
            elif cur_p is not None and cur_p >= float(row["target1"]):
                alert_txt = "🎯 Gün içi 1. hedef seviyesi görüldü."

        dyn_stops.append(dynamic_stop)
        live_rows.append({
            "No": int(row["id"]),
            "Mod": "Swing" if is_swing_pos else "Gün İçi",
            "Hisse": tk,
            "Alış": _fmt_tl(float(row["entry"])),
            "Güncel": f"{_fmt_tl(cur_p)} TL" if cur_p is not None else "veri yok",
            "Güncel Stop": _fmt_tl(dynamic_stop),
            "Hedef 1": _fmt_tl(float(row["target1"])),
            "Açık Lot": int(row["remaining_lot"]),
            "Gerçekleşen Net K/Z": f"{_fmt_tl(float(row['realized_pnl_net']))} TL",
            "Anlık K/Z": f"{unrealized:+,.2f} TL".replace(",", "X").replace(".", ",").replace("X", ".") if unrealized is not None else "veri yok",
            "Durum Uyarısı": alert_txt,
            "_raw_unrealized": unrealized,
        })

    enriched["dynamic_stop"] = dyn_stops
    return enriched, live_rows
