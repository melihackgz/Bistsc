from __future__ import annotations

CUSTOM_CSS = """<style>
#MainMenu, footer { visibility: hidden; }
.block-container {
    max-width: 1120px;
    padding-top: 1rem;
    padding-bottom: 2.5rem;
    font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
}

/* Üst Başlık */
.app-hero {
    background: linear-gradient(135deg, #0F172A 0%, #0F766E 100%);
    color: #F8FAFC;
    padding: 18px 22px;
    border-radius: 16px;
    margin-bottom: 12px;
    border: 1px solid rgba(255, 255, 255, 0.12);
}
.app-hero h1 {
    margin: 0;
    font-size: 1.35rem;
    font-weight: 750;
    letter-spacing: -0.01em;
    color: #FFFFFF;
}
.app-hero p {
    margin: 6px 0 0;
    font-size: 0.88rem;
    color: rgba(248, 250, 252, 0.86);
}

/* Kartlar - Açık ve Koyu Tema Uyumlu */
.sig-card {
    border: 1px solid rgba(148, 163, 184, 0.28);
    border-radius: 16px;
    padding: 16px 18px;
    margin: 10px 0 8px;
    background: rgba(148, 163, 184, 0.06);
}
.sig-card-live {
    border: 2px solid #0F766E;
    border-radius: 16px;
    padding: 16px 18px;
    margin: 10px 0 8px;
    background: rgba(15, 118, 110, 0.07);
}
.sig-top {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-start;
    gap: 10px;
}
.sig-tk {
    font-size: 1.35rem;
    font-weight: 800;
    letter-spacing: -0.01em;
}
.sig-sub {
    opacity: 0.82;
    font-size: 0.84rem;
    margin-top: 3px;
}
.sig-pill {
    padding: 5px 12px;
    border-radius: 999px;
    font-weight: 700;
    font-size: 0.78rem;
    color: #FFFFFF;
    white-space: nowrap;
}
.badge-live {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 6px;
    background: #0F766E;
    color: #FFFFFF;
    font-size: 0.70rem;
    font-weight: 700;
    margin-left: 8px;
    vertical-align: middle;
}
.badge-src {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 6px;
    background: #1E40AF;
    color: #FFFFFF;
    font-size: 0.70rem;
    font-weight: 700;
    margin-left: 8px;
    vertical-align: middle;
}

/* Görsel Skor Çubuğu */
.score-wrap {
    margin: 10px 0 8px;
}
.score-meta {
    display: flex;
    justify-content: space-between;
    font-size: 0.78rem;
    opacity: 0.85;
    margin-bottom: 4px;
}
.score-track {
    width: 100%;
    height: 8px;
    border-radius: 999px;
    background: rgba(148, 163, 184, 0.25);
    overflow: hidden;
}
.score-fill {
    height: 100%;
    border-radius: 999px;
}

/* Seviye Şeridi (Stop -> Referans -> T1 -> T2) */
.lvl-strip {
    margin: 10px 0;
    padding: 10px 12px;
    border-radius: 12px;
    background: rgba(148, 163, 184, 0.08);
    border: 1px solid rgba(148, 163, 184, 0.20);
}
.lvl-bar {
    position: relative;
    height: 8px;
    border-radius: 999px;
    background: linear-gradient(90deg, #DC2626 0%, #2563EB 32%, #16A34A 68%, #059669 100%);
    margin: 6px 0 8px;
}
.lvl-grid {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 8px;
}
@media (min-width: 640px) {
    .lvl-grid {
        grid-template-columns: repeat(4, 1fr);
    }
    .app-hero h1 {
        font-size: 1.5rem;
    }
}
.lvl-box {
    border-radius: 10px;
    padding: 8px 10px;
    background: rgba(148, 163, 184, 0.10);
}
.lvl-box small {
    display: block;
    font-size: 0.73rem;
    opacity: 0.78;
    margin-bottom: 2px;
}
.lvl-box b {
    font-size: 0.98rem;
}

/* Bilgi ve Boş Durum Kutuları */
.empty-state {
    border: 1px dashed rgba(148, 163, 184, 0.45);
    border-radius: 14px;
    padding: 20px;
    text-align: center;
    margin: 12px 0;
    background: rgba(148, 163, 184, 0.05);
}
.legal-anchor {
    font-size: 0.78rem;
    opacity: 0.80;
    margin-top: 4px;
}
</style>"""
