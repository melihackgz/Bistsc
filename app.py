from __future__ import annotations
import pandas as pd
import streamlit as st
from streamlit_autorefresh import st_autorefresh

from config import (
    DEFAULT_BSMV_RATE, DEFAULT_COMMISSION_RATE, DEFAULT_MIN_PRICE,
    DEFAULT_SLIPPAGE_RATE, MAX_HEAVY_ANALYSIS_CANDIDATES, PROFILES, TZ
)
from data.bist_rules import bist_market_status, get_calendar_warning, get_user_banned_tickers
from data.sources import (
    clear_all_data_caches, get_daily_with_health, get_fundamentals_with_health
)
from data.universe import load_universe, refresh_universe_from_web
from risk.portfolio import evaluate_open_positions, evaluate_portfolio_risk
from storage.repository import (
    get_banned_tickers, get_trades, get_user_tickers, init_db, save_banned_tickers
)
from strategy.analyzer import build_daily_summary_table
from strategy.fundamental import compute_fundamental_score
from strategy.signals import build_market_regime
from ui.components import render_legal_disclaimer, render_legal_footer, render_source_health_panel
from ui.glossary import render_onboarding_and_glossary
from ui.styles import CUSTOM_CSS
from ui.tab_opportunities import render_opportunities_tab
from ui.tab_portfolio import render_portfolio_tab
from ui.tab_search import render_search_tab

st.set_page_config(page_title="BIST Karar Destek Tarayıcı", page_icon="📈", layout="wide")
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

init_db()

if "last_toast" in st.session_state:
    st.toast(st.session_state.pop("last_toast"), icon="📌")

st.markdown(
    '<div class="app-hero">'
    '<h1>📈 BIST Nicel Karar Destek & Tarama Platformu</h1>'
    '<p>Eğitim ve karar destek amaçlı teknik, bilanço ve risk yönetimi analiz aracı</p>'
    '</div>',
    unsafe_allow_html=True,
)
render_legal_disclaimer(expanded=False)
render_onboarding_and_glossary()
st_autorefresh(interval=10 * 60 * 1000, key="auto_refresh_timer")

user_extra_tickers = get_user_tickers()
universe_res = load_universe(extra_tickers=user_extra_tickers)
if universe_res.warning:
    st.warning(f"⚠️ **Evren Uyarısı:** {universe_res.warning}")

cal_warn = get_calendar_warning()
if cal_warn:
    st.warning(f"📅 **Takvim Uyarısı:** {cal_warn}")

live_prices = st.session_state.setdefault("live_prices", {})
live_times = st.session_state.setdefault("live_times", {})

# Ayarlar açılır panelde tutulur; böylece sonuçlar sayfada ilk görünen öğe olur (Aşama 4-1)
with st.expander("⚙️ Strateji, Bütçe, Fiyat Tabanı ve Maliyet Ayarları", expanded=False):
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        capital = st.number_input("Toplam Portföy Bütçesi (TL)", min_value=5_000, max_value=100_000_000, value=50_000, step=5_000)
    with c2:
        mode = st.selectbox("Analiz Ufku", ["⚡ Gün İçi (Aynı Gün Kapanış)", "🌊 Birkaç Günlük / Haftalık (Swing)"], index=1)
    with c3:
        prof = st.selectbox("Filtre Profili", list(PROFILES), index=1)
    with c4:
        min_price = st.number_input("Min. Hisse Fiyatı (TL)", min_value=0.5, max_value=500.0, value=DEFAULT_MIN_PRICE, step=0.5)

    a1, a2, a3, a4 = st.columns(4)
    with a1:
        risk_pct = st.slider("İşlem Başı Maks. Risk (%)", 0.25, 2.5, 1.0, 0.25)
    with a2:
        comm_bps = st.number_input("Komisyon (On Binde)", min_value=0.0, max_value=50.0, value=DEFAULT_COMMISSION_RATE * 10000, step=0.5)
    with a3:
        slip_bps = st.number_input("Tahmini Kayma (On Binde)", min_value=0.0, max_value=100.0, value=DEFAULT_SLIPPAGE_RATE * 10000, step=1.0)
    with a4:
        tf = st.selectbox("Bilanço Eşiği (Swing)", ["Kapalı", "Orta (50+)", "Sıkı (65+)"], index=1)

    default_banned, banned_src = get_user_banned_tickers()
    banned_input = st.text_input(
        f"Kullanıcı Yönetimli Tedbir / Yasaklı Hisse Listesi ({banned_src})",
        value=", ".join(sorted(default_banned)),
        help="Virgül veya boşlukla ayırın. Liste otomatik KAP'tan çekilmez; güncelliğini siz kontrol edersiniz.",
    )
    banned_set = {x.strip().upper() for x in banned_input.replace(",", " ").split() if x.strip()}
    _, banned_updated_at = get_banned_tickers()
    st.warning("Tedbir listesinin resmî kaynaklardan güncelliği otomatik doğrulanmaz. İşlem öncesi KAP/VBTS duyurularını kontrol edin.")
    if banned_updated_at:
        age_days = (pd.Timestamp.now(TZ) - pd.Timestamp(banned_updated_at)).total_seconds() / 86400
        if age_days > 7:
            st.warning(f"⚠️ Tedbir listesi {age_days:.0f} gündür güncellenmedi.")
        else:
            st.caption(f"Liste son kaydedilme: {banned_updated_at}.")
    else:
        st.caption("Başlangıç tedbir listesi boştur; izlediğiniz tedbirli hisseleri ekleyip kaydedebilirsiniz.")
    if st.button("💾 Tedbir listesini SQLite'a kaydet"):
        save_banned_tickers(banned_set)
        st.success("Kullanıcı listesi kaydedildi.")
        st.rerun()

    u1, u2, u3 = st.columns(3)
    with u1:
        if st.button("🔄 Verileri & Önbelleği Yenile", use_container_width=True):
            clear_all_data_caches()
            st.cache_data.clear()
            st.rerun()
    with u2:
        if st.button("🌐 BIST Evrenini Güncelle (hisseler.txt)", use_container_width=True):
            ok_u, msg_u = refresh_universe_from_web()
            (st.success if ok_u else st.error)(msg_u)
    with u3:
        if st.button("🧹 Manuel Fiyatları Sıfırla", use_container_width=True):
            st.session_state["live_prices"] = {}
            st.session_state["live_times"] = {}
            st.rerun()

rv, c_lo, c_hi, r_lo, r_hi, min_tl, min_atr = PROFILES[prof]
params = {
    "capital": capital,
    "risk_pct": risk_pct,
    "rvol": rv,
    "chg_lo": c_lo,
    "chg_hi": c_hi,
    "rsi_lo": r_lo,
    "rsi_hi": r_hi,
    "comm": comm_bps / 10000.0,
    "bsmv": DEFAULT_BSMV_RATE,
    "slip": slip_bps / 10000.0,
}
min_temel = {"Kapalı": 0, "Orta (50+)": 50, "Sıkı (65+)": 65}[tf] if "Birkaç Günlük" in mode else 0

state, m_msg = bist_market_status()
{"open": st.success, "early": st.warning, "late": st.warning, "closed": st.info}[state]("🕒 " + m_msg)

all_query_tickers = tuple(sorted(set(universe_res.tickers + ["XU100"])))
with st.spinner("BIST günlük verileri yükleniyor..."):
    daily_all, health_list = get_daily_with_health(all_query_tickers)

xu100_df = daily_all.get("XU100", pd.DataFrame())
daily_stocks = {k: v for k, v in daily_all.items() if k != "XU100"}
market_regime = build_market_regime(xu100_df, daily_stocks) if not xu100_df.empty else None
if "Birkaç Günlük" in mode and xu100_df.empty:
    st.warning("XU100 verisi bulunamadı. Endeks + piyasa genişliği rejim filtresi doğrulanamadığından Swing sinyalleri uygun sayılmayacaktır.")

dtab = build_daily_summary_table(daily_stocks, min_tl, min_atr, banned_set, min_price=min_price) if daily_stocks else pd.DataFrame()
passed_df = dtab[dtab["Geçti"]].sort_values("İşlem (M TL)", ascending=False) if not dtab.empty else pd.DataFrame()
all_passed_tickers = passed_df["Hisse"].tolist() if not passed_df.empty else []
analyzed_tickers = all_passed_tickers[:MAX_HEAVY_ANALYSIS_CANDIDATES]
truncated_count = max(0, len(all_passed_tickers) - len(analyzed_tickers))

render_source_health_panel(
    health_list,
    {
        "universe": len(universe_res.tickers),
        "loaded": len(daily_stocks),
        "passed_pre": len(all_passed_tickers),
        "analyzed": len(analyzed_tickers),
        "truncated": truncated_count,
    },
)

if "Birkaç Günlük" in mode and analyzed_tickers:
    fund_map, _ = get_fundamentals_with_health(tuple(analyzed_tickers))
    fs_map = {t: compute_fundamental_score(fund_map.get(t, {})) for t in analyzed_tickers}
else:
    fund_map = {}
    fs_map = {t: (None, 0, [], "SANAYI") for t in analyzed_tickers}

# Portföy risk sınırı ve açık hisseler (Günlüğe Ekle kontrolü için)
all_trades_df = get_trades()
open_trades_df = (
    all_trades_df[(all_trades_df["status"] == "AÇIK") & (all_trades_df["remaining_lot"] > 0)].copy()
    if not all_trades_df.empty
    else pd.DataFrame()
)
open_tickers = set(open_trades_df["ticker"].tolist()) if not open_trades_df.empty else set()
enriched_open, _ = evaluate_open_positions(open_trades_df, daily_stocks, live_prices, params)
pre_port_risk = evaluate_portfolio_risk(
    enriched_open, capital, {k: f"{v.get('sector') or ''} {v.get('industry') or ''}".strip() for k, v in fund_map.items()}
)
can_open_new = bool(pre_port_risk["can_open_new"])

tab_opp, tab_search, tab_port = st.tabs([
    "🎯 Fırsatlar",
    "🔎 Hisse Ara",
    "📒 Portföyüm",
])

with tab_opp:
    render_opportunities_tab(
        mode=mode,
        prof=prof,
        params=params,
        min_temel=min_temel,
        min_price=min_price,
        dtab=dtab,
        analyzed_tickers=analyzed_tickers,
        daily_stocks=daily_stocks,
        xu100_df=xu100_df,
        market_regime=market_regime,
        fund_map=fund_map,
        fs_map=fs_map,
        live_prices=live_prices,
        live_times=live_times,
        can_open_new=can_open_new,
        open_tickers=open_tickers,
    )
    render_legal_footer()

with tab_search:
    render_search_tab(
        mode=mode,
        params=params,
        min_tl=min_tl,
        min_atr=min_atr,
        min_price=min_price,
        banned_set=banned_set,
        universe_tickers=universe_res.tickers,
        daily_stocks=daily_stocks,
        xu100_df=xu100_df,
        market_regime=market_regime,
        can_open_new=can_open_new,
        open_tickers=open_tickers,
    )
    render_legal_footer()

with tab_port:
    render_portfolio_tab(
        mode=mode,
        capital=capital,
        params=params,
        daily_stocks=daily_stocks,
        fund_map=fund_map,
        live_prices=live_prices,
    )
    render_legal_footer()
