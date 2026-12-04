from __future__ import annotations
from typing import Dict, Set
import pandas as pd
import streamlit as st
from data.bist_rules import normalize_ticker
from data.sources import (
    fetch_single_stock_daily, get_fundamentals_with_health, get_intraday_with_health
)
from indicators.technical import atr
from storage.repository import add_user_ticker, get_user_tickers, remove_user_ticker
from strategy.analyzer import (
    analyze_stock_intraday, analyze_stock_swing,
    evaluate_single_stock_guards, inspect_limited_bars
)
from strategy.fundamental import compute_fundamental_score
from ui.components import render_signal_card, tl


def render_search_tab(
    *,
    mode: str,
    params: dict,
    min_tl: float,
    min_atr: float,
    min_price: float,
    banned_set: Set[str],
    universe_tickers: list[str],
    daily_stocks: Dict[str, pd.DataFrame],
    xu100_df: pd.DataFrame,
    market_regime: pd.DataFrame | None,
    can_open_new: bool,
    open_tickers: Set[str],
) -> None:
    st.markdown("#### 🔎 Tekil Hisse Arama & Detaylı Kontrol")
    st.caption("Evrendeki hisselerden seçebilir veya evrende olmayan bir BIST kodunu (örn. `A1CAP`, `THYAO.IS`) doğrudan arayabilirsiniz.")

    live_prices = st.session_state.setdefault("live_prices", {})
    live_times = st.session_state.setdefault("live_times", {})

    with st.form("single_stock_form"):
        c1, c2, c3, c4 = st.columns([1.8, 1.8, 1.3, 1.0])
        with c1:
            sel_uni = st.selectbox("Evrenden Seç", [""] + sorted(universe_tickers), index=0)
        with c2:
            typed_tk = st.text_input("Veya Sembol Yaz (Evren Dışı Dahil)", placeholder="Örn: A1CAP, THYAO").strip()
        with c3:
            q_price = st.number_input("Manuel Fiyat (TL)", min_value=0.0, value=0.0, step=0.05)
        with c4:
            st.write("")
            st.write("")
            q_submit = st.form_submit_button("Analiz Et", use_container_width=True, type="primary")

    if q_submit:
        raw_input = typed_tk or sel_uni
        norm_t = normalize_ticker(raw_input)
        st.session_state["active_custom_ticker"] = norm_t
        if norm_t and q_price > 0:
            live_prices[norm_t] = q_price
            live_times[norm_t] = pd.Timestamp.now().strftime("%H:%M")

    act_t = st.session_state.get("active_custom_ticker", "")
    if not act_t:
        st.markdown(
            '<div class="empty-state">Analiz etmek istediğiniz BIST sembolünü yukarıdan seçin veya yazın.</div>',
            unsafe_allow_html=True,
        )
        return

    user_list = get_user_tickers()
    in_universe = act_t in universe_tickers

    d1d_s = daily_stocks.get(act_t, pd.DataFrame())
    src_note = "Evren Önbelleği"
    diag = None
    if d1d_s.empty or len(d1d_s) < 80:
        with st.spinner(f"{act_t} verisi kaynaklardan kontrol ediliyor..."):
            diag = fetch_single_stock_daily(act_t)
        if not diag["df"].empty:
            d1d_s = diag["df"]
            src_note = diag["source"]

    # Evren dışı semboller için kalıcı SQLite kullanıcı listesi yönetimi
    if not d1d_s.empty:
        col_u1, col_u2 = st.columns([3, 1])
        with col_u1:
            st.caption(f"Sembol: **{act_t}** • Veri Kaynağı: **{src_note}** • Mevcut Bar: **{len(d1d_s)} gün**")
        with col_u2:
            if act_t in user_list:
                if st.button("➖ Listemden Çıkar", key=f"rm_user_{act_t}", use_container_width=True):
                    remove_user_ticker(act_t)
                    st.toast(f"{act_t} kullanıcı listesinden çıkarıldı.")
                    st.rerun()
            elif not in_universe:
                if st.button("➕ Listeme Ekle", key=f"add_user_{act_t}", use_container_width=True):
                    add_user_ticker(act_t)
                    st.toast(f"{act_t} kalıcı kullanıcı listenize eklendi; sonraki taramalara dahil edilecektir.")
                    st.rerun()

    if diag and diag["status"] == "invalid":
        st.error(f"❌ {diag['error']}")
        return
    if d1d_s.empty:
        err_txt = diag["error"] if diag else "Kaynak veri vermedi (sembol geçersiz olabilir)."
        st.error(f"❌ **{act_t} için veri alınamadı:** {err_txt}")
        return

    guards = evaluate_single_stock_guards(act_t, d1d_s, banned_set, min_tl, min_atr, min_price=min_price)
    if act_t in banned_set:
        st.error(f"⛔ **TEDBİR UYARISI:** {act_t} kullanıcı tedbir/yasaklı listesinde yer alıyor!")

    if len(d1d_s) < 80:
        lim_info = inspect_limited_bars(d1d_s)
        last_c = float(d1d_s["Close"].iloc[-1])
        st.warning(
            f"⚠️ **{act_t} için yalnızca {lim_info['bar_count']} günlük veri var, tam Swing puanlaması için en az 80 gün gerekli** "
            f"(ör. yeni halka arz). Son kapanış: **{tl(last_c)} TL**."
        )
        c_ok, c_miss = st.columns(2)
        with c_ok:
            st.markdown("**Hesaplanabilenler:**")
            for item in lim_info["computable"]:
                st.write("✅ " + item)
        with c_miss:
            st.markdown("**Hesaplanamayan Kriterler:**")
            for item in lim_info["missing"]:
                st.write("⬜ " + item)
        st.markdown("**Mevcut Güvenlik Kontrolleri:**")
        for g in guards:
            st.write(f"{'✅' if g['ok'] else '⚠️'} **{g['name']}:** {g['detail']}")
        return

    f_single, _ = get_fundamentals_with_health((act_t,))
    info_s = f_single.get(act_t, {})
    sc_s, _, frows_s, _ = compute_fundamental_score(info_s)
    d_atr_s = float(atr(d1d_s).iloc[-1])
    man_p = live_prices.get(act_t)

    if "Gün İçi" in mode:
        intra_s, _ = get_intraday_with_health((act_t,))
        d15_s = intra_s.get(act_t, pd.DataFrame())
        if not d15_s.empty:
            item_s = analyze_stock_intraday(
                act_t, d15_s, d1d_s, params, d_atr_s,
                live_price=man_p, price_source=src_note, updated_at=live_times.get(act_t),
                benchmark=xu100_df, regime=market_regime,
            )
            chart_s = d15_s
        else:
            st.warning(f"{act_t}: 15 dakikalık veri bulunamadı. Gün İçi modu için Swing verisiyle ikame yapılmadı.")
            item_s = None
            chart_s = pd.DataFrame()
    else:
        item_s = analyze_stock_swing(
            act_t, d1d_s, params, d_atr_s,
            temel_puan=sc_s, live_price=man_p, price_source=src_note,
            updated_at=live_times.get(act_t), benchmark=xu100_df, regime=market_regime,
        )
        chart_s = d1d_s

    if item_s:
        render_signal_card(
            item_s, info_s, frows_s, mode,
            chart_df=chart_s, key_prefix="single",
            can_open_new=can_open_new, open_tickers=open_tickers, guards=guards,
        )
