from __future__ import annotations
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from config import MAX_POSITION_WEIGHT, MAX_TOTAL_RISK_PCT, PROFILES
from data.bist_rules import (
    bist_market_status, get_bist_daily_limits, is_at_ceiling,
    normalize_ticker, round_to_tick, should_show_intraday_close_warning
)
from data.corporate_actions import detect_unadjusted_split_anomaly
from data.sources import (
    clear_all_data_caches, fetch_single_stock_daily, get_daily_with_health
)
from data.universe import load_universe
from exceptions import ValidationError
from indicators.technical import atr, compute_flow, ema, is_session_in_progress, rsi
from risk.exit_rules import evaluate_exit_bar, replay_position_history
from risk.notifier import sanitize_telegram_error, send_telegram_alert
from risk.portfolio import evaluate_open_positions, evaluate_portfolio_risk
from risk.position import calculate_position_size
from storage.repository import (
    add_to_watchlist, add_trade, add_user_ticker, get_banned_tickers,
    get_trades, get_user_tickers, get_watchlist, init_db,
    save_banned_tickers, save_scan_snapshots, update_trade_status
)
from strategy.analyzer import (
    analyze_stock_swing, build_daily_summary_table,
    evaluate_single_stock_guards, inspect_limited_bars
)
from strategy.fundamental import classify_bist_sector, normalize_debt_to_equity
from strategy.planner import compute_smart_plan
from strategy.signals import build_market_regime, build_swing_signals


def _synthetic_trend_frame(periods: int = 180, daily_step: float = 0.15) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=periods, freq="B", tz="Europe/Istanbul")
    increments = np.resize(np.array([daily_step, -0.05, -0.05]), periods)
    close = 50 + np.cumsum(increments)
    volume = np.full(periods, 1_000_000.0)
    volume[-1] = 2_500_000.0
    return pd.DataFrame(
        {
            "Open": close - 0.05,
            "High": close + 0.15,
            "Low": close - 0.20,
            "Close": close,
            "Volume": volume,
        },
        index=idx,
    )


class TestBistRulesAndTickers(unittest.TestCase):
    def test_bist_tick_rounding_and_limits(self):
        self.assertEqual(round_to_tick(18.436, "nearest"), 18.44)
        self.assertEqual(round_to_tick(45.13, "down"), 45.12)
        self.assertEqual(round_to_tick(102.33, "up"), 102.40)
        floor_p, ceil_p = get_bist_daily_limits(100.0)
        self.assertEqual(floor_p, 90.00)
        self.assertEqual(ceil_p, 110.00)
        self.assertTrue(is_at_ceiling(110.00, 100.0))

    def test_normalize_ticker_formats(self):
        self.assertEqual(normalize_ticker(" thyao.is "), "THYAO")
        self.assertEqual(normalize_ticker("a1cap"), "A1CAP")
        self.assertEqual(normalize_ticker("  isctr.IS "), "ISCTR")
        self.assertEqual(normalize_ticker("ihlas"), "IHLAS")

    def test_1730_and_half_day_arife_warnings(self):
        ts = pd.Timestamp("2026-11-30 17:30", tz="Europe/Istanbul")
        self.assertEqual(bist_market_status(ts)[0], "late")
        self.assertTrue(should_show_intraday_close_warning(ts))
        self.assertFalse(should_show_intraday_close_warning(pd.Timestamp("2026-11-30 17:29", tz="Europe/Istanbul")))
        self.assertFalse(should_show_intraday_close_warning(pd.Timestamp("2026-12-05 17:45", tz="Europe/Istanbul")))

        # 2026-10-28 Arife (yarım gün: 12:40 kapanış)
        arife_open = pd.Timestamp("2026-10-28 11:30", tz="Europe/Istanbul")
        arife_late = pd.Timestamp("2026-10-28 12:15", tz="Europe/Istanbul")
        arife_closed = pd.Timestamp("2026-10-28 12:45", tz="Europe/Istanbul")
        self.assertTrue(is_session_in_progress(arife_open))
        self.assertTrue(is_session_in_progress(arife_late))
        self.assertFalse(is_session_in_progress(arife_closed))
        self.assertTrue(should_show_intraday_close_warning(arife_late))
        self.assertFalse(should_show_intraday_close_warning(arife_closed))

        # Resmi tatil
        holiday = pd.Timestamp("2026-10-29 11:00", tz="Europe/Istanbul")
        self.assertFalse(is_session_in_progress(holiday))


class TestRiskAndExitRules(unittest.TestCase):
    def test_position_sizing_uses_config_weight_and_33_pct_t1(self):
        res_zero = calculate_position_size(entry=400.0, stop=370.0, target1=460.0, capital=1_000.0, risk_pct=1.0)
        self.assertFalse(res_zero.affordable)
        self.assertEqual(res_zero.lot, 0)

        res_ok = calculate_position_size(entry=100.0, stop=95.0, target1=110.0, capital=100_000.0, risk_pct=2.0)
        self.assertTrue(res_ok.affordable)
        self.assertLessEqual(res_ok.total_cost, 100_000.0 * MAX_POSITION_WEIGHT * 1.01)
        expected_t1_lot = round(res_ok.lot * 0.33)
        self.assertEqual(res_ok.t1_sell_lot, expected_t1_lot)

    def test_exit_rule_33_partial_cost_stop_ema20_and_time_stops(self):
        # T1 alınmazsa 5 iş günü zaman stopu
        s_no_t1 = {"entry": 100.0, "stop": 95.0, "target1": 110.0, "qty": 10, "t1_taken": False, "days": 0}
        safe_bar = {"Open": 101.0, "High": 103.0, "Low": 99.0, "Close": 102.0, "ema20": 98.0}
        for _ in range(4):
            s_no_t1, acts = evaluate_exit_bar(s_no_t1, safe_bar)
            self.assertFalse(s_no_t1.get("closed", False))
        s_no_t1, acts = evaluate_exit_bar(s_no_t1, safe_bar)
        self.assertTrue(s_no_t1["closed"])
        self.assertIn("5 iş günü", acts[-1]["reason"])

        # T1 alınırsa %33 satılır, stop maliyet tamponlu girişe çekilir, 15 iş günü zaman stopu olur
        s_t1 = {"entry": 100.0, "stop": 95.0, "target1": 108.0, "qty": 9, "t1_taken": False, "days": 0}
        t1_bar = {"Open": 102.0, "High": 109.0, "Low": 101.0, "Close": 107.0, "ema20": 100.0}
        s_t1, acts = evaluate_exit_bar(s_t1, t1_bar, cost_buffer=0.003)
        self.assertEqual(acts[0]["type"], "PARTIAL")
        self.assertEqual(acts[0]["qty"], 3)
        self.assertEqual(s_t1["qty"], 6)
        self.assertTrue(s_t1["t1_taken"])
        self.assertGreaterEqual(s_t1["stop"], 100.3)

        # T1 sonrası EMA20 altı kapanışta çıkış
        ema_break = {"Open": 106.0, "High": 106.5, "Low": 101.0, "Close": 101.5, "ema20": 102.0}
        s_t1, acts_ema = evaluate_exit_bar(s_t1, ema_break)
        self.assertTrue(s_t1["closed"])
        self.assertEqual(acts_ema[-1]["reason"], "EMA20 altı kapanış")

    def test_replay_position_history_respects_already_partial_and_15_day_limit(self):
        idx = pd.date_range("2025-01-01", periods=16, freq="B")
        hist = pd.DataFrame({
            "Open": np.full(16, 104.0),
            "High": np.full(16, 106.0),
            "Low": np.full(16, 103.0),
            "Close": np.full(16, 105.0),
            "ema20": np.full(16, 101.0),
        }, index=idx)
        state, actions = replay_position_history(
            entry=100.0, initial_stop=95.0, target1=105.0, lot=6,
            history=hist, already_partial=True, cost_buffer=0.003,
        )
        # already_partial=True olduğundan tekrar PARTIAL üretmemeli ve 15. günde kapanmalı
        self.assertFalse(any(a["type"] == "PARTIAL" for a in actions))
        self.assertTrue(state["closed"])
        self.assertEqual(state["days"], 15)
        self.assertGreaterEqual(state["stop"], 100.3)

    def test_telegram_token_sanitized_from_errors(self):
        secret_tok = "123456789:ABCdefGHI_jklMNOpqr"
        raw_err = f"HTTPSConnectionPool(host='api.telegram.org'): Max retries exceeded with url: /bot{secret_tok}/sendMessage"
        cleaned = sanitize_telegram_error(raw_err, secret_tok)
        self.assertNotIn(secret_tok, cleaned)
        self.assertIn("bot***", cleaned)

        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": secret_tok, "TELEGRAM_CHAT_ID": "999"}):
            with patch("risk.notifier.requests.post", side_effect=RuntimeError(raw_err)):
                ok, msg = send_telegram_alert("test")
        self.assertFalse(ok)
        self.assertNotIn(secret_tok, msg)


class TestFundamentalAndStorage(unittest.TestCase):
    def test_turkish_sector_classification_handles_dotted_i(self):
        self.assertEqual(classify_bist_sector("SİGORTA", ""), "FINANS")
        self.assertEqual(classify_bist_sector("GAYRİMENKUL YATIRIM ORTAKLIĞI", ""), "GYO")
        self.assertEqual(classify_bist_sector("HOLDİNG VE YATIRIM", ""), "HOLDING")
        self.assertEqual(classify_bist_sector("Financial Services", "Banks - Regional"), "FINANS")

    def test_debt_to_equity_normalization_is_source_aware(self):
        self.assertAlmostEqual(normalize_debt_to_equity(8, "Yahoo Finance"), 0.08)
        self.assertAlmostEqual(normalize_debt_to_equity(140, "Yahoo Finance"), 1.4)
        self.assertAlmostEqual(normalize_debt_to_equity(1.4, "İş Yatırım"), 1.4)
        self.assertIsNone(normalize_debt_to_equity(8, None))

    def test_storage_v4_migration_and_trade_validations(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test.sqlite"
            init_db(db)
            with sqlite3.connect(db) as conn:
                ver = conn.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0]
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertEqual(ver, 4)
            self.assertTrue({"trades", "fills", "banned_tickers", "user_tickers", "watchlist"}.issubset(tables))

            # Başlangıç tedbir listesi boş olmalı (2-10)
            banned, _ = get_banned_tickers(db)
            self.assertEqual(banned, set())
            save_banned_tickers({"thyao.is", "a1cap"}, db)
            self.assertEqual(get_banned_tickers(db)[0], {"THYAO", "A1CAP"})

            # Kullanıcı listesi & takip listesi
            add_user_ticker("a1cap.is", db)
            self.assertEqual(get_user_tickers(db), {"A1CAP"})
            add_to_watchlist("THYAO", "Takip notu", db)
            self.assertEqual(get_watchlist(db)["ticker"].tolist(), ["THYAO"])

            # Aynı hisse ikinci kez açık eklenemez
            add_trade("Swing", "TEST", 100, 90, 110, 120, 9, db)
            with self.assertRaises(ValidationError):
                add_trade("Swing", "TEST", 101, 91, 111, 121, 5, db)

            # AÇIK iken satış fiyatı girilirse ValidationError
            with self.assertRaises(ValidationError):
                update_trade_status(1, "AÇIK", exit_price=105.0, db_path=db)

            # Alış fiyatı değişince stop/hedefler yeniden hesaplanır
            update_trade_status(1, "AÇIK", new_entry=102.0, db_path=db)
            row = get_trades(db).iloc[0]
            self.assertEqual(row["stop"], 92.0)

            # T1 %33 kısmi satış (9 * 0.33 = 3)
            update_trade_status(1, "KISMİ KÂR (T1)", 112.0, db_path=db)
            row = get_trades(db).iloc[0]
            self.assertEqual(row["remaining_lot"], 6)

            # KAPAT otomatik durum türetir
            update_trade_status(1, "KAPAT", 115.0, db_path=db)
            closed = get_trades(db).iloc[0]
            self.assertEqual(closed["status"], "KÂR İLE KAPATILDI")
            self.assertEqual(closed["remaining_lot"], 0)

            # Snapshot retention
            saved = save_scan_snapshots([
                ("2020-01-01T10:00:00+03:00", "Swing", "OLD", 10, 9, 12, 80, "Test"),
                ("2099-01-01T10:00:00+03:00", "Swing", "NEW", 10, 9, 12, 80, "Test"),
            ], retention_days=30, db_path=db)
            self.assertEqual(saved, 2)


class TestSignalsAnalyzerAndDataFallback(unittest.TestCase):
    def test_corporate_action_lookback_covers_85_days(self):
        idx = pd.date_range("2025-01-01", periods=90, freq="B")
        close = np.full(90, 100.0)
        # 50 gün önceki bölünme (eski 30 günlük pencere kaçırıyordu)
        close[40] = 85.0
        flagged, _ = detect_unadjusted_split_anomaly(pd.DataFrame({"Close": close}, index=idx))
        self.assertTrue(flagged)

    def test_rvol_excludes_today_and_live_price_preserves_rvol(self):
        stock = _synthetic_trend_frame(periods=180)
        bench = _synthetic_trend_frame(periods=180, daily_step=0.07)
        sig = build_swing_signals(stock, benchmark=bench)
        # Son bar hacmi 2_500_000, önceki 20 bar hacmi 1_000_000 -> RVOL tam 2.50 olmalı
        self.assertAlmostEqual(float(sig["rvol"].iloc[-1]), 2.5, places=4)
        self.assertEqual(len([c for c in sig.columns if c.startswith("check_") or c == "regime_ok"]), 7)

        # Seans içinde bugünün yarım barını hariç tutar ve canlı fiyat RVOL'u bozmaz
        session_now = pd.Timestamp("2024-09-10 11:30", tz="Europe/Istanbul")
        stock_today = stock.copy()
        p_cfg = PROFILES["🛡️ Sakin Profil"]
        params = {
            "capital": 50_000.0, "risk_pct": 1.0,
            "rvol": p_cfg[0], "chg_lo": p_cfg[1], "chg_hi": p_cfg[2],
            "rsi_lo": p_cfg[3], "rsi_hi": p_cfg[4],
            "comm": 0.0005, "bsmv": 0.05, "slip": 0.001,
        }
        res_no_live = analyze_stock_swing("TEST", stock_today, params, 1.0, benchmark=bench, now=session_now)
        res_live = analyze_stock_swing("TEST", stock_today, params, 1.0, live_price=99.0, benchmark=bench, now=session_now)
        self.assertIsNotNone(res_no_live)
        self.assertIsNotNone(res_live)
        self.assertEqual(res_no_live["RVOL"], res_live["RVOL"])
        self.assertEqual(res_live["Fiyat"], 99.0)

    def test_universe_allows_alphanumeric_tickers_like_a1cap(self):
        res = load_universe()
        self.assertIn("A1CAP", res.tickers)
        self.assertIn("TRALT", res.tickers)
        self.assertIn("TRMET", res.tickers)

    def test_data_fallback_chain_and_single_stock_fallback(self):
        clear_all_data_caches()
        df_mock = _synthetic_trend_frame(periods=100)
        with patch("data.sources.fetch_yahoo_bulk", return_value=({}, "Yahoo rate limit")), \
             patch("data.sources.HAS_TV_FEED", True), \
             patch("data.sources.fetch_tv_history", return_value=({"A1CAP": df_mock}, None)), \
             patch("data.sources.fetch_isyatirim_daily", return_value=({"THYAO": df_mock}, None)):
            out, health = get_daily_with_health(("A1CAP", "THYAO"))
            self.assertIn("A1CAP", out)
            self.assertIn("THYAO", out)
            self.assertGreaterEqual(len(health), 2)

        # Tekil analiz fallback ve yetersiz bar ayrımı
        short_df = _synthetic_trend_frame(periods=25)
        with patch("data.sources.fetch_yahoo_bulk", return_value=({}, "yok")), \
             patch("data.sources.HAS_TV_FEED", False), \
             patch("data.sources.fetch_isyatirim_daily", return_value=({"YENI": short_df}, None)):
            diag = fetch_single_stock_daily("yeni.is")
            self.assertEqual(diag["status"], "insufficient")
            self.assertEqual(diag["bar_count"], 25)
            lim = inspect_limited_bars(short_df)
            self.assertIn("EMA(50) trend kontrolü (en az 50 gün gerekli)", lim["missing"])

    def test_single_stock_guards_and_portfolio_mode_separation(self):
        df = _synthetic_trend_frame(periods=100)
        guards = evaluate_single_stock_guards("BANNED1", df, {"BANNED1"}, min_tl_m=10.0, min_atr=1.0, min_price=5.0)
        self.assertFalse(guards[0]["ok"])

        open_df = pd.DataFrame([
            {
                "id": 1, "created_at": "2024-01-01T10:00:00+03:00", "mode": "⚡ Gün İçi (Aynı Gün Kapanış)",
                "ticker": "INTRA", "entry": 50.0, "stop": 48.0, "target1": 54.0, "target2": 58.0,
                "lot": 10, "remaining_lot": 10, "partial_t1_taken": 0, "realized_pnl_net": 0.0,
            },
            {
                "id": 2, "created_at": "2024-01-01T10:00:00+03:00", "mode": "🌊 Swing",
                "ticker": "NODATA", "entry": 50.0, "stop": 48.0, "target1": 54.0, "target2": 58.0,
                "lot": 10, "remaining_lot": 10, "partial_t1_taken": 0, "realized_pnl_net": 0.0,
            },
        ])
        params = {"comm": 0.0005, "bsmv": 0.05, "slip": 0.001}
        _, rows = evaluate_open_positions(open_df, {"INTRA": df}, {}, params)
        # Gün içi pozisyonda Swing zaman stopu tetiklenmemeli
        self.assertNotIn("Zaman stopu", rows[0]["Durum Uyarısı"])
        # Verisi olmayan açık pozisyonda "veri yok" gösterilmeli
        self.assertEqual(rows[1]["Güncel"], "veri yok")
        self.assertIn("Veri yok", rows[1]["Durum Uyarısı"])


if __name__ == "__main__":
    unittest.main()
