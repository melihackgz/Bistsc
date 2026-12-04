"""Cron / GitHub Actions ile arka planda çalıştırılıp sonuçları SQLite'a yazan görev."""
from __future__ import annotations
import pandas as pd
from config import (
    DEFAULT_BSMV_RATE, DEFAULT_COMMISSION_RATE, DEFAULT_MIN_PRICE,
    DEFAULT_SLIPPAGE_RATE, PROFILES, SNAPSHOT_RETENTION_DAYS, TZ
)
from data.bist_rules import get_user_banned_tickers
from data.sources import get_daily_with_health
from data.universe import load_universe
from indicators.technical import ema
from logger import get_logger
from risk.exit_rules import replay_position_history
from risk.notifier import send_telegram_alert
from storage.repository import (
    get_trades, get_user_tickers, init_db, save_scan_snapshots
)
from strategy.analyzer import analyze_stock_swing, build_daily_summary_table
from strategy.signals import build_market_regime

log = get_logger("scheduled_scan")


def run_background_scan(profile_name: str = "⚖️ Dengeli") -> dict:
    init_db()
    uni = load_universe(extra_tickers=get_user_tickers())
    banned, _ = get_user_banned_tickers()
    symbols = tuple(sorted(set(uni.tickers + ["XU100"])))
    daily_all, _ = get_daily_with_health(symbols)
    xu100 = daily_all.get("XU100", pd.DataFrame())
    daily = {k: v for k, v in daily_all.items() if k != "XU100"}
    regime = build_market_regime(xu100, daily) if not xu100.empty else None

    rv, c_lo, c_hi, r_lo, r_hi, min_tl, min_atr = PROFILES[profile_name]
    dtab = build_daily_summary_table(daily, min_tl, min_atr, banned, min_price=DEFAULT_MIN_PRICE)
    passed = dtab[dtab["Geçti"]].sort_values("İşlem (M TL)", ascending=False) if not dtab.empty else pd.DataFrame()

    params = {
        "capital": 50_000.0,
        "risk_pct": 1.0,
        "rvol": rv,
        "chg_lo": c_lo,
        "chg_hi": c_hi,
        "rsi_lo": r_lo,
        "rsi_hi": r_hi,
        "comm": DEFAULT_COMMISSION_RATE,
        "bsmv": DEFAULT_BSMV_RATE,
        "slip": DEFAULT_SLIPPAGE_RATE,
    }
    now_iso = pd.Timestamp.now(TZ).isoformat(timespec="seconds")

    snapshot_rows = []
    full_matches = []
    for _, row in passed.iterrows():
        ticker = row["Hisse"]
        history = daily.get(ticker)
        if history is None or history.empty:
            continue
        res = analyze_stock_swing(
            ticker, history, params, float(row["DailyATR"]),
            temel_puan=None, benchmark=xu100, regime=regime,
        )
        if res is None:
            continue
        # Yalnızca tüm teknik kriterleri geçen adayları kaydet
        if res["Puan"] == res["Toplam"]:
            snapshot_rows.append((
                now_iso, "Arka Plan Tarama", ticker,
                res["Fiyat"], res["Stop"], res["Hedef1"],
                round(float(res["Genel"]), 2), "ScheduledJob / Swing (Tam Kriter)",
            ))
            full_matches.append(res)

    saved = save_scan_snapshots(snapshot_rows, retention_days=SNAPSHOT_RETENTION_DAYS)

    # Açık Swing pozisyonları için stop/T1/EMA20/zaman stopu kontrolü
    exit_alerts = []
    trades_df = get_trades()
    if not trades_df.empty:
        open_swing = trades_df[
            (trades_df["status"] == "AÇIK")
            & (trades_df["remaining_lot"] > 0)
            & (trades_df["mode"].str.contains("Swing|Birkaç Günlük", case=False, na=True))
        ]
        cost_buffer = 2 * (DEFAULT_COMMISSION_RATE * (1 + DEFAULT_BSMV_RATE) + DEFAULT_SLIPPAGE_RATE)
        for _, trow in open_swing.iterrows():
            tk = trow["ticker"]
            hist = daily.get(tk)
            if hist is None or hist.empty:
                continue
            hist = hist.copy()
            hist["ema20"] = ema(hist["Close"], 20)
            created = pd.Timestamp(trow["created_at"])
            if hist.index.tz is not None and created.tzinfo is None:
                created = created.tz_localize(hist.index.tz)
            hist = hist[hist.index > created]
            if hist.empty:
                continue
            state_exit, actions = replay_position_history(
                float(trow["entry"]),
                float(trow["stop"]),
                float(trow["target1"]),
                int(trow["remaining_lot"]),
                hist,
                already_partial=bool(trow["partial_t1_taken"]),
                cost_buffer=cost_buffer,
            )
            if state_exit.get("closed"):
                exit_alerts.append(f"🛑 {tk}: {actions[-1]['reason']} tetiklendi.")
            elif any(a["type"] == "PARTIAL" for a in actions) and not bool(trow["partial_t1_taken"]):
                exit_alerts.append(f"🎯 {tk}: T1 (%33 kısmi satış) seviyesi tetiklendi.")

    if full_matches or exit_alerts:
        lines = ["<b>BIST Arka Plan Tarama Özeti</b>"]
        if full_matches:
            lines.append(f"• Tüm kriterleri karşılayan ({len(full_matches)}):")
            for m in full_matches[:10]:
                lines.append(f"  - {m['Hisse']}: {m['Fiyat']:.2f} TL | Stop: {m['Stop']:.2f} | T1: {m['Hedef1']:.2f} (Skor {m['Genel']:.0f})")
        if exit_alerts:
            lines.append("• Açık Pozisyon Uyarıları:")
            lines.extend(f"  - {a}" for a in exit_alerts)
        send_telegram_alert("\n".join(lines))

    log.info("Arka plan taraması tamamlandı: %d tam kriter adayı kaydedildi, %d pozisyon uyarısı.", saved, len(exit_alerts))
    return {"saved": saved, "exit_alerts": len(exit_alerts)}


if __name__ == "__main__":
    run_background_scan()
