from __future__ import annotations
from typing import Dict
import pandas as pd
import streamlit as st
from config import T1_PARTIAL_FRACTION, TZ
from data.bist_rules import normalize_ticker, should_show_intraday_close_warning
from data.sources import get_fundamentals_with_health
from exceptions import ValidationError
from indicators.technical import ema
from risk.notifier import send_telegram_alert
from risk.portfolio import evaluate_open_positions, evaluate_portfolio_risk
from storage.repository import (
    add_to_watchlist, delete_trade, export_df_to_excel_bytes,
    get_scan_snapshots, get_trade_fills, get_trades, get_watchlist,
    remove_from_watchlist, update_trade_status
)
from ui.components import tl


def render_portfolio_tab(
    *,
    mode: str,
    capital: float,
    params: dict,
    daily_stocks: Dict[str, pd.DataFrame],
    fund_map: Dict[str, dict],
    live_prices: Dict[str, float],
) -> dict:
    st.subheader("📒 Portföyüm: İşlem Günlüğü, Takip Listesi & Risk Özeti")
    tdf = get_trades()
    open_df = tdf[(tdf["status"] == "AÇIK") & (tdf["remaining_lot"] > 0)].copy() if not tdf.empty else pd.DataFrame()

    enriched_open, live_rows = evaluate_open_positions(open_df, daily_stocks, live_prices, params)

    # Açık pozisyonların sektör bilgisini Gün İçi modda da çek (2-6)
    combined_fund = dict(fund_map)
    if not open_df.empty:
        missing_sec = tuple(sorted({tk for tk in open_df["ticker"] if tk not in combined_fund}))
        if missing_sec:
            extra_fund, _ = get_fundamentals_with_health(missing_sec)
            combined_fund.update(extra_fund)

    sector_lookup = {k: f"{v.get('sector') or ''} {v.get('industry') or ''}".strip() for k, v in combined_fund.items()}
    port_risk = evaluate_portfolio_risk(enriched_open, capital, sector_lookup)

    m1, m2, m3 = st.columns(3)
    m1.metric("Açık Pozisyon", f"{port_risk['open_count']} / 5")
    m2.metric("Toplam Açık Risk (TL)", f"{tl(port_risk['total_risk_tl'])} TL")
    m3.metric("Portföy Risk Oranı", f"%{port_risk['total_risk_pct']:.2f} (Sınır %4,0)")

    for w in port_risk["warnings"]:
        st.warning(f"⚠️ **Portföy Uyarısı:** {w}")

    now_local = pd.Timestamp.now(TZ)
    has_intraday_open = (not open_df.empty) and bool(open_df["mode"].str.contains("Gün İçi", case=False, na=False).any())
    if ("Gün İçi" in mode or has_intraday_open) and not open_df.empty and should_show_intraday_close_warning(now_local):
        st.error("⏰ **Seans Kapanış Uyarısı:** Kapanışa 30 dakikadan az kaldı; gün içi açık pozisyonları kontrol edin.")

    if live_rows:
        st.markdown("**📡 Açık Pozisyonların Canlı Durumu**")
        display_df = pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_")} for r in live_rows])
        st.dataframe(display_df, use_container_width=True, hide_index=True)

        if st.button("📲 Açık Pozisyon Özetini Telegram'a Gönder"):
            msg_lines = ["<b>BIST Açık Pozisyon Özeti</b>"] + [
                f"• {r['Hisse']} ({r['Mod']}): {r['Güncel']} (Anlık K/Z: {r['Anlık K/Z']}) - {r['Durum Uyarısı']}"
                for r in live_rows
            ]
            ok_tg, msg_tg = send_telegram_alert("\n".join(msg_lines))
            (st.success if ok_tg else st.warning)(msg_tg)

    if not tdf.empty:
        d_exp1, d_exp2 = st.columns(2)
        with d_exp1:
            st.download_button(
                "⬇️ İşlem Günlüğünü CSV İndir",
                data=tdf.to_csv(index=False).encode("utf-8-sig"),
                file_name="bist_islem_gunlugu.csv",
                mime="text/csv",
                use_container_width=True,
            )
        with d_exp2:
            st.download_button(
                "⬇️ İşlem Günlüğünü Excel (.xlsx) İndir",
                data=export_df_to_excel_bytes(tdf),
                file_name="bist_islem_gunlugu.xlsx",
                use_container_width=True,
            )

        st.markdown("**Tüm İşlem Geçmişi**")
        st.dataframe(tdf, use_container_width=True, hide_index=True)

        with st.container(border=True):
            st.markdown("**✏️ İşlem Güncelle / Kapat / Sil**")
            sel_id = st.selectbox("Kayıt Seç", tdf["id"].tolist())
            cur_r = tdf[tdf["id"] == sel_id].iloc[0]
            fill_history = get_trade_fills(int(sel_id))
            if not fill_history.empty:
                st.caption("Gerçekleşen kısmi / tam satış kayıtları")
                st.dataframe(fill_history, use_container_width=True, hide_index=True)

            remaining_for_sale = max(1, int(cur_r["remaining_lot"]))
            default_t1_lot = min(max(1, round(remaining_for_sale * T1_PARTIAL_FRACTION)), max(1, remaining_for_sale - 1))

            with st.form(f"edit_form_{sel_id}"):
                e1, e2, e3, e4, e5 = st.columns(5)
                with e1:
                    n_entry = st.number_input("Alış Fiyatı", min_value=0.01, value=float(cur_r["entry"]), step=0.05)
                with e2:
                    n_stop = st.number_input("Stop Fiyatı", min_value=0.01, value=float(cur_r["stop"]), step=0.05)
                with e3:
                    n_lot = st.number_input("Lot", min_value=1, value=int(cur_r["lot"]), step=1)
                with e4:
                    st_opts = ["AÇIK", "KAPAT"]
                    if int(cur_r["remaining_lot"]) >= 2 and not bool(cur_r["partial_t1_taken"]):
                        st_opts.insert(1, "KISMİ KÂR (T1)")
                    n_stat = st.selectbox("İşlem Aksiyonu", st_opts, index=0)
                with e5:
                    n_exit = st.number_input("Satış Fiyatı (Açık ise 0)", min_value=0.0, value=float(cur_r["exit_price"] or 0.0), step=0.05)

                n_sell_lot = st.number_input(
                    "T1'de satılacak lot (varsayılan: kalan lotun %33'ü)",
                    min_value=1,
                    max_value=max(1, remaining_for_sale - 1),
                    value=default_t1_lot,
                    step=1,
                    disabled=(n_stat != "KISMİ KÂR (T1)" or remaining_for_sale < 2),
                )
                s_click = st.form_submit_button("💾 Kaydet", use_container_width=True, type="primary")

            if s_click:
                try:
                    update_trade_status(
                        sel_id,
                        n_stat,
                        n_exit if n_exit > 0 else None,
                        new_entry=n_entry,
                        new_lot=n_lot,
                        new_stop=n_stop,
                        sell_lot=int(n_sell_lot),
                        partial_t1_taken=(n_stat == "KISMİ KÂR (T1)"),
                        commission_rate=params["comm"],
                        bsmv_rate=params["bsmv"],
                    )
                    st.session_state["last_toast"] = f"✅ #{sel_id} güncellendi."
                    st.rerun()
                except ValidationError as exc:
                    st.error(f"❌ Doğrulama Hatası: {exc}")

            # 2 adımlı silme onayı (1A-E)
            del_key = f"confirm_delete_{sel_id}"
            if not st.session_state.get(del_key, False):
                if st.button("🗑️ Bu Kaydı Sil", key=f"req_del_{sel_id}"):
                    st.session_state[del_key] = True
                    st.rerun()
            else:
                st.warning(f"⚠️ #{sel_id} ({cur_r['ticker']}) kaydını kalıcı olarak silmek istediğinizden emin misiniz?")
                cd1, cd2 = st.columns(2)
                if cd1.button("✅ Evet, Kalıcı Sil", key=f"conf_del_{sel_id}", type="primary", use_container_width=True):
                    delete_trade(sel_id)
                    st.session_state.pop(del_key, None)
                    st.session_state["last_toast"] = f"🗑️ #{sel_id} silindi."
                    st.rerun()
                if cd2.button("Vazgeç", key=f"cancel_del_{sel_id}", use_container_width=True):
                    st.session_state.pop(del_key, None)
                    st.rerun()
    else:
        st.markdown(
            '<div class="empty-state">Henüz işlem günlüğüne eklenmiş bir pozisyon yok. '
            'Fırsatlar veya Hisse Ara bölümünden <b>Günlüğe Ekle</b> ile kayıt oluşturabilirsiniz.</div>',
            unsafe_allow_html=True,
        )

    st.divider()
    st.markdown("**⭐ Kalıcı Takip Listesi**")
    with st.form("watchlist_add_form"):
        w1, w2, w3 = st.columns([1.5, 2.5, 1.0])
        w_tk = w1.text_input("Sembol", placeholder="THYAO")
        w_note = w2.text_input("Not (İsteğe Bağlı)", placeholder="EMA20 desteği izleniyor")
        w_btn = w3.form_submit_button("Ekle", use_container_width=True)
    if w_btn and w_tk.strip():
        try:
            added = add_to_watchlist(normalize_ticker(w_tk), w_note)
            st.toast(f"⭐ {added} takip listesine eklendi.")
            st.rerun()
        except ValidationError as exc:
            st.error(str(exc))

    wdf = get_watchlist()
    if wdf.empty:
        st.caption("Takip listeniz henüz boş.")
    else:
        w_rows = []
        for _, wr in wdf.iterrows():
            tk = wr["ticker"]
            df_w = daily_stocks.get(tk)
            last_p = f"{tl(float(df_w['Close'].iloc[-1]))} TL" if (df_w is not None and not df_w.empty) else "veri yok"
            w_rows.append({"Sembol": tk, "Son Kapanış": last_p, "Not": wr["note"], "Eklenme": wr["added_at"]})
        st.dataframe(pd.DataFrame(w_rows), use_container_width=True, hide_index=True)
        rm_sel = st.selectbox("Takip Listesinden Çıkar", [""] + wdf["ticker"].tolist(), key="rm_watch_sel")
        if rm_sel and st.button("Takip Listesinden Kaldır", key="rm_watch_btn"):
            remove_from_watchlist(rm_sel)
            st.rerun()

    st.divider()
    st.markdown("**🕒 Son Arka Plan Tarama Kayıtları**")
    snapshots = get_scan_snapshots(limit=100)
    if snapshots.empty:
        st.caption("Henüz arka plan tarama kaydı yok.")
    else:
        st.dataframe(snapshots, use_container_width=True, hide_index=True)

    return port_risk
