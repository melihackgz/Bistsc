# BIST Nicel Karar Destek ve Tarama Platformu

Eğitim ve karar destek amaçlı Borsa İstanbul teknik, bilanço ve risk yönetimi tarayıcısı.

## Kurulum ve Çalıştırma
```bash
pip install -r requirements.txt
streamlit run app.py
```

TradingView sağlayıcıları isteğe bağlıdır:
```bash
pip install -r requirements-optional.txt
```

## Tedbir Listesi, Takip Listesi ve İşlem Günlüğü
- Tedbirli hisse listesi `journal.db` (veya `BIST_DB_PATH`) içindeki SQLite tablosunda kullanıcı tarafından yönetilir; başlangıçta boştur ve otomatik KAP isteği yapılmaz. İşlem öncesi KAP/VBTS kontrolü gerekir.
- Canlı Swing çıkış kuralı (`risk/exit_rules.py`):
  - **T1 (%33 Kısmi Satış):** 1. hedef görüldüğünde pozisyonun %33'ü azaltılır ve stop, maliyet tamponlu giriş seviyesine çekilir.
  - **EMA20 Altı Kapanış:** T1 sonrası kalan lot, günlük kapanış EMA20 altına indiğinde çıkış uyarısı üretir.
  - **Zaman Stopu:** T1 alınmadıysa 5 iş günü, T1 alındıysa 15 iş günüdür.
- Satışlar `fills` tablosuna yazılır. Açık lot, gerçekleşen satışların toplamı düşülerek hesaplanır; gerçekleşen net K/Z alış/satış komisyonu ile BSMV'yi içerir.

## Birim Testleri ve Kod Kalitesi
```bash
pytest -v
ruff check .
```

## Arka Plan Tarayıcısı (Cron / GitHub Actions)
```bash
python -m jobs.scheduled_scan
```
GitHub Actions şablonu `.github/workflows/scheduled_scan.yml` dosyasında yer alır.

## Docker ve Kalıcı Depolama
```bash
docker build -t bist-scanner .
docker run -p 8501:8501 -v bist_data:/app/data bist-scanner
```
Konteyner içinde veritabanı `BIST_DB_PATH=/app/data/journal.db` üzerinden kalıcı volume'da saklanır.
