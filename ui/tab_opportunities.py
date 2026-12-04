from __future__ import annotations
from typing import Dict, Set
import pandas as pd
import streamlit as st
from data.sources import get_intraday_with_health, get_tv_realtime_snapshot
from strategy.analyzer import analyze_stock_intraday, analyze_stock_swing
from ui.components import render_signal_card


@st.cache_data(ttl=300, show_spinner=False)
def _cached_swing_scan(
    cache_sig: str,
    analyzed_tickers: tuple[str, ...],
    params_items: tuple[tuple[str, float], ...],
    live_items: tuple[tuple[str, float], ...],
    live_times_items: tuple[tuple[str, str], ...],
    tv_snaps_items: tuple[tuple[str, float], ...],
    tv_time: str,
    atr_items: tuple[tuple[str, float], ...],
    temel_items: tuple[tuple[str, int | None], ...],
    _daily_stocks: Dict[str, pd.DataFrame],
    _xu100_df: pd.DataFrame,
    _market_regime: pd.DataFrame | None,
) -> list[dict]:
    params = dict(params_items)
    live_prices = dict(live_items)
    live_times = dict(live_times_items)
    tv_snaps = dict(tv_snaps_items)
    atr_map = dict(atr_items)
    temel_map = dict(temel_items)
    results = []
    for t in analyzed_tickers:
        d1d_t = _daily_stocks.get(t)
        if d1d_t is None or d1d_t.empty:
            continue
        man_p = live_prices.get(t)
        eff_p = man_p or tv_snaps.get(t)
        src_l = "TradingView (Gecikmeli Olabilir)" if (not man_p and tv_snaps.get(t)) else "Piyasa Verisi"
        upd_l = live_times.get(t) if man_p else (tv_time if tv_snaps.get(t) else None)
        it = analyze_stock_swing(
            t, d1d_t, params, atr_map[t],
            temel_puan=temel_map.get(t),
            live_price=eff_p,
            price_source=src_l,
            updated_at=upd_l,
            benchmark=_xu100_df,
            regime=_market_regime,
        )
        if it:
            it["IsLive"] = bool(man_p)
            results.append(it)
    return results


def render_opportunities_tab(
    *,
    mode: str,
    prof: str,
    params: dict,
    min_temel: int,
    min_price: float,
    dtab: pd.DataFrame,
    analyzed_tickers: list[str],
    daily_stocks: Dict[str, pd.DataFrame],
    xu100_df: pd.DataFrame,
    market_regime: pd.DataFrame | None,
    fund_map: Dict[str, dict],
    fs_map: Dict[str, tuple],
    live_prices: Dict[str, float],
    live_times: Dict[str, str],
    can_open_new: bool,
    open_tickers: Set[str],
) -> None:
    st.caption(
        f"Aktif Profil (**{prof}**): RVOL >= **{params['rvol']:.1f}x** • "
        f"Değişim: **%{params['chg_lo']:+.1f} .. %{params['chg_hi']:+.1f}** • "
        f"RSI: **{params['rsi_lo']:.0f} – {params['rsi_hi']:.0f}**"
    )

    # Ön elemede elenen hisselerin özeti
    if not dtab.empty:
        total_n = len(dtab)
        passed_n = int(dtab["Geçti"].sum())
        if total_n > passed_n:
            with st.expander(f"ℹ️ Ön Eleme Özeti: {total_n} hisseden {passed_n} tanesi geçti, {total_n - passed_n} hisse elendi"):
                c1, c2, c3, c4, c5, c6 = st.columns(6)
                c1.metric("Fiyat < " + f"{min_price:.0f} TL", int(dtab["FiyatAltı"].sum()))
                c2.metric("Likidite Düşük", int(dtab["LikiditeYetersiz"].sum()))
                c3.metric("ATR% Düşük", int(dtab["ATRYetersiz"].sum()))
                c4.metric("EMA20 Altı", int(dtab["TrendAltı"].sum()))
                c5.metric("Bölünme Şüphesi", int(dtab["SplitWarn"].sum()))
                c6.metric("Tedbirli Liste", int(dtab["Tedbirli"].sum()))

    if not analyzed_tickers:
        st.markdown(
            '<div class="empty-state"><b>Mevcut filtrelerle ön elemeyi geçen hisse bulunamadı.</b><br>'
            'Ayarlar panelinden filtre profilini veya fiyat/likidite eşiklerini esnetebilirsiniz.</div>',
            unsafe_allow_html=True,
        )
        return

    # Piyasa rejimi uygun değilse üstte net uyarı göster ve tüm piyasayı "1 kriteri eksik" listesine doldurma
    regime_ok_now = bool(market_regime["regime_ok"].iloc[-1]) if (market_regime is not None and not market_regime.empty) else False
    if not regime_ok_now:
        st.warning(
            "⚠️ **Piyasa Rejimi Uygun Değil:** XU100 endeksi veya piyasa genişliği (breadth) eşik altında. "
            "Rejim kriteri sağlanmadığı için hisseler '1 kriteri eksik' listesine eklenmedi."
        )

    drow = dtab.set_index("Hisse")
    tv_snaps, tv_time, _ = get_tv_realtime_snapshot(tuple(analyzed_tickers))
    results = []

    if "Gün İçi" in mode:
        intra_map, _ = get_intraday_with_health(tuple(analyzed_tickers))
        missing_intraday = [t for t in analyzed_tickers if intra_map.get(t) is None or intra_map.get(t).empty]
        if missing_intraday:
            st.warning(
                f"Gün İçi modu: {len(missing_intraday)} hissede 15 dakikalık veri yok; "
                f"Swing verisiyle ikame edilmedi. Örnekler: {', '.join(missing_intraday[:8])}"
            )
        for t in analyzed_tickers:
            d15_t = intra_map.get(t)
            if d15_t is None or d15_t.empty:
                continue
            man_p = live_prices.get(t)
            eff_p = man_p or tv_snaps.get(t)
            src_l = "TradingView (Gecikmeli Olabilir)" if (not man_p and tv_snaps.get(t)) else "Piyasa Verisi"
            upd_l = live_times.get(t) if man_p else (tv_time if tv_snaps.get(t) else None)
            it = analyze_stock_intraday(
                t, d15_t, daily_stocks[t], params, float(drow.loc[t, "DailyATR"]),
                live_price=eff_p, price_source=src_l, updated_at=upd_l,
                benchmark=xu100_df, regime=market_regime,
            )
            if it:
                it["IsLive"] = bool(man_p)
                it["_chart_df"] = d15_t
                results.append(it)
    else:
        last_bar = xu100_df.index[-1].isoformat() if not xu100_df.empty else "no_xu"
        cache_sig = f"{last_bar}|{len(daily_stocks)}|{prof}|{min_temel}"
        results = _cached_swing_scan(
            cache_sig=cache_sig,
            analyzed_tickers=tuple(analyzed_tickers),
            params_items=tuple(sorted((k, float(v)) for k, v in params.items())),
            live_items=tuple(sorted((k, float(v)) for k, v in live_prices.items())),
            live_times_items=tuple(sorted(live_times.items())),
            tv_snaps_items=tuple(sorted((k, float(v)) for k, v in tv_snaps.items())),
            tv_time=tv_time,
            atr_items=tuple((t, float(drow.loc[t, "DailyATR"])) for t in analyzed_tickers),
            temel_items=tuple((t, fs_map[t][0]) for t in analyzed_tickers),
            _daily_stocks=daily_stocks,
            _xu100_df=xu100_df,
            _market_regime=market_regime,
        )
        for it in results:
            it["_chart_df"] = daily_stocks.get(it["Hisse"])

    # Bilanço ayrıştırması (1B-T)
    if min_temel > 0 and "Birkaç Günlük" in mode:
        with_fund = [x for x in results if x["Temel"] is not None and x["Temel"] >= min_temel]
        no_fund = [x for x in results if x["Temel"] is None]
    else:
        with_fund = results
        no_fund = []

    full_match = sorted([x for x in with_fund if x["Puan"] == x["Toplam"]], key=lambda x: -x["Genel"])
    near_match = sorted(
        [x for x in with_fund if x["Puan"] == x["Toplam"] - 1 and (regime_ok_now or x.get("RegimeOk", False))],
        key=lambda x: -x["Genel"],
    )

    st.markdown(f"#### ✨ Tüm Kriterleri Karşılayanlar ({len(full_match)} hisse)")
    if not full_match:
        st.markdown(
            '<div class="empty-state">Şu an tüm teknik ve bilanço kriterlerini aynı anda karşılayan hisse yok.</div>',
            unsafe_allow_html=True,
        )
    else:
        lim_full = st.session_state.setdefault("limit_full_match", 12)
        for x in full_match[:lim_full]:
            t = x["Hisse"]
            render_signal_card(
                x, fund_map.get(t, {}), fs_map[t][2], mode,
                chart_df=x.get("_chart_df"), key_prefix="opp",
                can_open_new=can_open_new, open_tickers=open_tickers,
            )
        if len(full_match) > lim_full:
            if st.button(f"➕ Daha fazla göster ({len(full_match) - lim_full} hisse daha)", key="more_full_btn"):
                st.session_state["limit_full_match"] = lim_full + 12
                st.rerun()

    if near_match:
        st.markdown(f"#### 👀 1 Kriteri Eksik İzleme Listesi ({len(near_match)} hisse)")
        lim_near = st.session_state.setdefault("limit_near_match", 8)
        for x in near_match[:lim_near]:
            t = x["Hisse"]
            render_signal_card(
                x, fund_map.get(t, {}), fs_map[t][2], mode,
                chart_df=x.get("_chart_df"), key_prefix="near",
                can_open_new=can_open_new, open_tickers=open_tickers,
            )
        if len(near_match) > lim_near:
            if st.button(f"➕ Daha fazla göster ({len(near_match) - lim_near} hisse daha)", key="more_near_btn"):
                st.session_state["limit_near_match"] = lim_near + 8
                st.rerun()

    if no_fund:
        no_fund_pass_tech = sorted([x for x in no_fund if x["Puan"] == x["Toplam"]], key=lambda x: -x["Genel"])
        st.info(
            f"ℹ️ **Bilançosu Alınamayanlar ({len(no_fund)} hisse):** Bilanço verisi çekilemediği için yukarıdaki listeden ayrıldı "
            f"(teknik kriterlerin tamamını geçen: {len(no_fund_pass_tech)} hisse)."
        )
        if st.checkbox("Bilançosu alınamayanları da göster", value=False, key="show_no_fund_chk"):
            for x in sorted(no_fund, key=lambda item: (-item["Puan"], -item["Genel"]))[:12]:
                t = x["Hisse"]
                render_signal_card(
                    x, fund_map.get(t, {}), fs_map[t][2], mode,
                    chart_df=x.get("_chart_df"), key_prefix="nofund",
                    can_open_new=can_open_new, open_tickers=open_tickers,
                )
