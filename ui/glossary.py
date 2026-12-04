from __future__ import annotations
import streamlit as st

GLOSSARY_ITEMS = [
    ("Referans Seviye", "Analizin baz aldığı son tamamlanmış kapanış veya kullanıcının girdiği anlık fiyat seviyesidir. Yatırım tavsiyesi değildir."),
    ("Zarar Kes (Stop)", "Planlanan teknik destek seviyesinin altına inildiğinde zararı sınırlamak için izlenen referans çıkış seviyesidir."),
    ("T1 / T2 (Hedef Seviye)", "Risk-ödül oranına göre hesaplanan 1. ve 2. referans seviyelerdir. Swing kuralında T1'de lotun %33'ü azaltılır."),
    ("RVOL (Göreceli Hacim)", "Son günün işlem hacminin, bugünü içermeyen önceki 20 günlük ortalama hacme oranıdır. 1,5x üzeri normalden yüksek ilgiyi gösterir."),
    ("RSI (Göreceli Güç Endeksi)", "Son 14 günlük fiyat hareketlerinin hızını 0–100 arasında ölçen momentum göstergesidir."),
    ("EMA20 / EMA50", "Son 20 ve 50 işlem gününün üssel ağırlıklı fiyat ortalamalarıdır. Trend yönünü özetler."),
    ("ATR (Ortalama Gerçek Aralık)", "Hissenin günlük ortalama fiyat oynaklığını TL veya yüzde cinsinden ölçer; stop mesafesi buna göre ayarlanır."),
    ("Breadth (Piyasa Genişliği)", "Evrendeki hisselerin yüzde kaçının 50 günlük ortalaması üzerinde olduğunu gösterir."),
    ("Lot", "Borsa İstanbul'da 1 lot = 1 adet hisse senedidir."),
    ("BSMV & Kayma", "BSMV, aracı kurum komisyonu üzerinden alınan %5 vergidir. Kayma, emir ile gerçekleşen fiyat arasındaki olası fark payıdır."),
]


def render_onboarding_and_glossary() -> None:
    with st.expander("📘 Nasıl Okunur? İlk Açılış Rehberi & Terim Sözlüğü"):
        st.markdown(
            "**1. Fırsatlar:** Seçili filtre profiline ve piyasa rejimine göre teknik kriterleri karşılayan hisseleri listeler. "
            "Her karttaki **Seviye Şeridi**, referans seviye ile zarar kes ve T1/T2 seviyelerini yan yana gösterir.\n\n"
            "**2. Hisse Ara:** Evrende olsun veya olmasın dilediğiniz BIST sembolünü tekil olarak inceler, "
            "tedbir/likidite/bölünme kontrollerini gösterir ve isterseniz kalıcı listenize eklemenizi sağlar.\n\n"
            "**3. Portföyüm:** Eklediğiniz açık pozisyonları, dinamik stop (T1 sonrası maliyet tamponlu stop ve EMA20 altı kapanış) "
            "durumunu, takip listenizi ve toplam risk özetini takip eder."
        )
        st.markdown("**Kısa Terim Sözlüğü**")
        cols = st.columns(2)
        for idx, (term, desc) in enumerate(GLOSSARY_ITEMS):
            with cols[idx % 2]:
                st.markdown(f"**{term}:** {desc}")
