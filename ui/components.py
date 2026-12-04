from __future__ import annotations
import html
from typing import List, Optional, Set
import pandas as pd
import streamlit as st
from config import T1_PARTIAL_FRACTION, TZ
from data.sources import SourceHealth
from exceptions import ValidationError
from storage.repository import add_to_watchlist, add_trade
from strategy.analyzer import get_calibrated_label
from ui.charts import build_signal_candlestick_chart


def tl(x: float) -> str:
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def render_legal_disclaimer(expanded: bool = False) -> None:
    with st.expander("⚖️ Yasal Uyarı ve Sorumluluk Reddi (SPK Bildirimi)", expanded=expanded):
        st.warning(
            "⚖️ **Yasal Uyarı ve Sorumluluk Reddi (SPK Bildirimi):** Bu yazılım yalnızca **eğitim, istatistiksel analiz ve karar destek** "
            "amacıyla geliştirilmiştir. Üretilen teknik skorlar, destek/direnç seviyeleri ve pozisyon büyüklüğü hesaplamaları "
            "**yatırım danışmanlığı veya al-sat-tut tavsiyesi niteliği taşımaz**. Yatırım kararlarınızı kendi risk profilinize göre "
            "veriniz. Uygulamayı üçüncü kişilere veya abonelere açmayı planlıyorsanız **6362 sayılı Sermaye Piyasası Kanunu (SPK)** "
            "kapsamında yetkili hukuk danışmanından görüş almanız zorunludur."
        )


def render_legal_footer() -> None:
    st.markdown(
        '<div class="legal-anchor">⚖️ <b>Yasal Not:</b> Bu platformdaki tüm veriler ve planlar yalnızca eğitim ve karar destek amaçlıdır; '
        'yatırım danışmanlığı kapsamında değildir. Detaylar için sayfa başındaki <i>Yasal Uyarı</i> bölümünü açabilirsiniz.</div>',
        unsafe_allow_html=True,
    )


def render_source_health_panel(health_items: List[SourceHealth], scan_funnel: dict) -> None:
    with st.expander("🩺 Veri Kaynağı Sağlığı, Veri Yaşı ve Tarama Kapsamı"):
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Toplam Evren", f"{scan_funnel.get('universe', 0)} hisse")
        c2.metric("Verisi Gelen", f"{scan_funnel.get('loaded', 0)} hisse")
        c3.metric("Ön Filtre Geçen", f"{scan_funnel.get('passed_pre', 0)} hisse")
        c4.metric("Ağır Analiz / Kesilen", f"{scan_funnel.get('analyzed', 0)} / {scan_funnel.get('truncated', 0)}")

        rows = []
        for h in health_items:
            rows.append({
                "Kaynak": h.name,
                "Durum": "✅ Çalışıyor" if h.ok else "❌ Hata / Kapalı",
                "Gelen Hisse": h.count,
                "Son Mum Zamanı": h.last_bar_ts or "-",
                "Veri Yaşı (dk)": h.age_minutes if h.age_minutes is not None else "-",
                "Not / Hata": h.error or "Sorunsuz",
            })
        if rows:
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def _cb_apply_live(ticker: str, inp_key: str):
    val = float(st.session_state.get(inp_key, 0.0))
    live_dict = st.session_state.setdefault("live_prices", {})
    live_times = st.session_state.setdefault("live_times", {})
    if val > 0:
        live_dict[ticker] = val
        live_times[ticker] = pd.Timestamp.now(TZ).strftime("%H:%M")
    else:
        live_dict.pop(ticker, None)
        live_times.pop(ticker, None)


def _cb_clear_live(ticker: str, inp_key: str):
    st.session_state.setdefault("live_prices", {}).pop(ticker, None)
    st.session_state.setdefault("live_times", {}).pop(ticker, None)
    st.session_state[inp_key] = 0.0


def _cb_track_trade(mode_name: str, ticker: str, entry: float, stop: float, t1: float, t2: float, lot: int):
    try:
        add_trade(mode_name, ticker, entry, stop, t1, t2, lot)
        st.session_state["last_toast"] = f"✅ {ticker} ({tl(entry)} TL • {lot} lot) işlem günlüğüne eklendi!"
    except ValidationError as exc:
        st.session_state["last_toast"] = f"⚠️ {exc}"


def _cb_add_watchlist(ticker: str):
    try:
        add_to_watchlist(ticker)
        st.session_state["last_toast"] = f"⭐ {ticker} takip listesine eklendi."
    except ValidationError as exc:
        st.session_state["last_toast"] = f"⚠️ {exc}"


def render_signal_card(
    r: dict,
    info: dict,
    frows: list,
    mode_name: str,
    chart_df: pd.DataFrame | None = None,
    key_prefix: str = "opp",
    can_open_new: bool = True,
    open_tickers: Optional[Set[str]] = None,
    guards: Optional[List[dict]] = None,
) -> None:
    label, col = get_calibrated_label(r["Genel"])
    is_swing = "Birkaç Günlük" in mode_name or "Swing" in mode_name
    open_tickers = open_tickers or set()
    already_open = r["Hisse"] in open_tickers

    safe_ticker = html.escape(str(r["Hisse"]))
    raw_sector = info.get("sector") or info.get("industry") or ("Gün İçi Karar Destek" if not is_swing else "Çok Günlük Trend")
    safe_sector = html.escape(str(raw_sector))
    safe_src = html.escape(str(r.get("PriceSource", "Piyasa Verisi")))
    safe_upd = html.escape(str(r.get("UpdatedAt", "-")))
    safe_note = html.escape(str(r.get("PlanNote", "")))

    is_live = r.get("IsLive", False)
    card_cls = "sig-card-live" if is_live else "sig-card"
    badge = (
        f'<span class="badge-live">⚡ MANUEL FİYAT • {safe_upd}</span>'
        if is_live
        else f'<span class="badge-src">📡 {safe_src} • 🕒 {safe_upd}</span>'
    )
    score_pct = max(0.0, min(100.0, float(r["Genel"])))
    puan = int(r["Puan"])
    toplam = int(r["Toplam"])

    card_html = (
        f'<div class="{card_cls}">'
        f'<div class="sig-top"><div><div class="sig-tk">{safe_ticker}{badge}</div>'
        f'<div class="sig-sub">{safe_sector} • Referans Fiyat: <b>{tl(r["Fiyat"])} TL</b> (%{r["Değişim"]:+.1f}) • Kriter: <b>{puan}/{toplam}</b></div></div>'
        f'<div class="sig-pill" style="background:{col}">{html.escape(label)} • {score_pct:.0f}/100</div></div>'
        f'<div class="score-wrap">'
        f'<div class="score-meta"><span>Genel Uyum Skoru</span><span><b>{score_pct:.0f}/100</b> (Teknik {puan}/{toplam})</span></div>'
        f'<div class="score-track"><div class="score-fill" style="width:{score_pct:.0f}%;background:{col}"></div></div>'
        f'</div>'
        f'<div class="lvl-strip">'
        f'<small style="opacity:0.8">📐 {safe_note}</small>'
        f'<div class="lvl-bar"></div>'
        f'<div class="lvl-grid">'
        f'<div class="lvl-box"><small>Zarar Kes (Stop)</small><b style="color:#DC2626">{tl(r["Stop"])} TL</b></div>'
        f'<div class="lvl-box"><small>Referans Seviye</small><b>{tl(r["Fiyat"])} TL</b></div>'
        f'<div class="lvl-box"><small>1. Hedef (T1)</small><b style="color:#15803D">{tl(r["Hedef1"])} TL</b></div>'
        f'<div class="lvl-box"><small>2. Hedef (T2)</small><b style="color:#0F766E">{tl(r["Hedef2"])} TL</b></div>'
        f'</div></div></div>'
    )
    st.markdown(card_html, unsafe_allow_html=True)

    live_dict = st.session_state.setdefault("live_prices", {})
    inp_key = f"inp_live_{key_prefix}_{mode_name}_{r['Hisse']}"
    if inp_key not in st.session_state:
        st.session_state[inp_key] = float(live_dict.get(r["Hisse"], 0.0))

    if is_live:
        cols = st.columns([1.8, 1.2, 0.9, 1.3, 1.0])
    else:
        cols = st.columns([2.0, 1.25, 1.3, 1.0])

    with cols[0]:
        st.number_input(
            f"{r['Hisse']} Manuel Fiyat",
            min_value=0.0, step=0.05, format="%.2f", key=inp_key, label_visibility="collapsed"
        )
    with cols[1]:
        st.button("⚡ Fiyatı Uygula", key=f"btn_live_{key_prefix}_{mode_name}_{r['Hisse']}", use_container_width=True, on_click=_cb_apply_live, args=(r["Hisse"], inp_key))
    if is_live:
        with cols[2]:
            st.button("🧹 Temizle", key=f"btn_clr_{key_prefix}_{mode_name}_{r['Hisse']}", use_container_width=True, on_click=_cb_clear_live, args=(r["Hisse"], inp_key))
        track_col, watch_col = cols[3], cols[4]
    else:
        track_col, watch_col = cols[2], cols[3]

    pos = r["Pos"]
    disable_track = (not pos.affordable) or (not r.get("PlanValid", True)) or (not can_open_new) or already_open
    with track_col:
        st.button(
            "📝 Günlüğe Ekle" if not already_open else "📌 Günlükte Açık",
            key=f"log_{key_prefix}_{mode_name}_{r['Hisse']}",
            use_container_width=True,
            type="primary",
            disabled=disable_track,
            on_click=_cb_track_trade,
            args=(mode_name, r["Hisse"], r["Fiyat"], r["Stop"], r["Hedef1"], r["Hedef2"], pos.lot),
        )
    with watch_col:
        st.button(
            "⭐ Takibe Al",
            key=f"watch_{key_prefix}_{mode_name}_{r['Hisse']}",
            use_container_width=True,
            on_click=_cb_add_watchlist,
            args=(r["Hisse"],),
        )

    if already_open:
        st.info(f"ℹ️ {r['Hisse']} için portföyünüzde zaten açık bir pozisyon bulunuyor.")
    elif not can_open_new:
        st.warning("⚠️ Portföy pozisyon veya toplam risk sınırına (%4) ulaşıldığı için yeni işlem eklenemiyor.")

    if r.get("IsWide", False):
        st.error("🚫 **Geniş Stop:** Stop mesafesi ATR sınırını aşıyor; plan geçersiz sayıldı ve günlüğe eklenemez.")
    elif not pos.affordable:
        st.error(f"🚫 **Pozisyon Boyutu Uyarısı:** {pos.reason}")
    else:
        t1_pct = int(round(T1_PARTIAL_FRACTION * 100))
        st.info(
            f"📌 **Risk Bazlı Pozisyon Planı:** **{pos.lot} lot** (Maliyet + Komisyon/BSMV: **~{tl(pos.total_cost)} TL**) • "
            f"Stop Riski: **{tl(pos.expected_stop_loss_tl)} TL** • "
            f"1. Hedefte (%{t1_pct} = {pos.t1_sell_lot} lot satış) Net Beklenti: **{tl(pos.expected_t1_gain_tl)} TL**."
        )

    with st.expander(f"📊 {r['Hisse']} Grafik, Kriterler ve Bilanço Detayları"):
        if chart_df is not None and not chart_df.empty:
            fig = build_signal_candlestick_chart(
                chart_df, r["Hisse"], r["Fiyat"], r["Stop"], r["Hedef1"], r["Hedef2"], is_intraday=not is_swing
            )
            st.plotly_chart(fig, use_container_width=True)

        st.caption(
            f"🔎 **Veri Dayanağı:** Fiyat Kaynağı = `{r.get('PriceSource')}` | "
            f"Bilanço Kaynağı = `{info.get('_source', 'Yok')}` | Güncelleme = `{r.get('UpdatedAt')}`"
        )
        if guards:
            st.markdown("**Ön Eleme & Güvenlik Kontrolleri:**")
            for g in guards:
                st.write(f"{'✅' if g['ok'] else '⚠️'} **{g['name']}:** {g['detail']}")

        st.markdown("**Teknik Kriter Özeti:**")
        for lbl, ok in r["Kontroller"]:
            st.write(("✅ " if ok else "❌ ") + lbl)
        if is_swing and frows:
            st.markdown("**Sektör & Enflasyon Uyumlu Bilanço Kontrolleri:**")
            for n, v, rule, good in frows:
                st.write(f"{'✅' if good else '⬜'} {n}: **{v}** (Eşik: {rule})")
