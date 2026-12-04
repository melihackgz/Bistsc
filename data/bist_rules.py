from __future__ import annotations
import math
import re
from typing import Optional, Set, Tuple
import pandas as pd
from config import BIST_CALENDAR_MAX_YEAR, BIST_HALF_DAYS, BIST_HOLIDAYS, TZ

# Borsa İstanbul Pay Piyasası Fiyat Adımı Tablosu (BIST Yönergesi)
TICK_TABLE = [
    (20.00, 0.01),
    (50.00, 0.02),
    (100.00, 0.05),
    (250.00, 0.10),
    (500.00, 0.25),
    (1000.00, 0.50),
    (2500.00, 1.00),
    (float("inf"), 2.50),
]

_TR_UPPER_MAP = str.maketrans({"i": "İ", "ı": "I", "ğ": "Ğ", "ü": "Ü", "ş": "Ş", "ö": "Ö", "ç": "Ç"})


def normalize_ticker(raw: str) -> str:
    """Sembol girişini normalize eder: boşluk temizler, büyük harf yapar, .IS sonekini kaldırır."""
    if not raw:
        return ""
    s = str(raw).strip()
    # Türkçe İ/ı harflerini ASCII BIST sembol standardına çevir
    s = s.replace("İ", "I").replace("ı", "I").replace("i", "I").upper()
    if s.endswith(".IS"):
        s = s[:-3]
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s


def get_tick_size(price: float) -> float:
    p = max(0.01, float(price))
    for upper, step in TICK_TABLE:
        if p < upper:
            return step
    return 2.50


def round_to_tick(price: float, direction: str = "nearest") -> float:
    p = max(0.01, float(price))
    step = get_tick_size(p)
    ratio = p / step
    if direction == "down":
        ticks = math.floor(ratio + 1e-9)
    elif direction == "up":
        ticks = math.ceil(ratio - 1e-9)
    else:
        ticks = round(ratio)
    return round(max(step, ticks * step), 2)


def get_bist_daily_limits(prev_close: float) -> Tuple[float, float]:
    """Önceki kapanışa göre BIST ±%10 taban ve tavan fiyatlarını geçerli adıma yuvarlar."""
    floor_p = round_to_tick(prev_close * 0.90, direction="up")
    ceil_p = round_to_tick(prev_close * 1.10, direction="down")
    return floor_p, ceil_p


def is_at_ceiling(price: float, prev_close: float) -> bool:
    if prev_close <= 0:
        return False
    _, ceil_p = get_bist_daily_limits(prev_close)
    return round_to_tick(price, "nearest") >= ceil_p


def clamp_to_bist_band(price: float, prev_close: float) -> Tuple[float, bool]:
    floor_p, ceil_p = get_bist_daily_limits(prev_close)
    if price < floor_p:
        return floor_p, True
    if price > ceil_p:
        return ceil_p, True
    return price, False


def bist_market_status(now: pd.Timestamp | None = None) -> Tuple[str, str]:
    now = now or pd.Timestamp.now(TZ)
    d_str = now.strftime("%Y-%m-%d")
    hm = (now.hour, now.minute)

    if now.weekday() >= 5 or d_str in BIST_HOLIDAYS:
        return "closed", "BIST bugün kapalı (Hafta sonu / Resmi-Dini Tatil). Veriler son işlem gününe aittir."

    is_half = d_str in BIST_HALF_DAYS
    close_hm = (12, 40) if is_half else (18, 10)
    if hm < (9, 40) or hm > close_hm:
        return "closed", "Borsa şu an kapalı. Görünen rakamlar son işlem gününe aittir."
    if is_half and hm >= (12, 10):
        return "late", "Arife (yarım gün) seansı kapanmak üzere (12:40). Gün içi pozisyon riskini gözden geçirin."
    if hm < (10, 15):
        return "early", "Açılış seansı / ilk 15 dk oynaklığı yüksek. 10:15 sonrası daha sağlıklıdır."
    if not is_half and (18, 0) <= hm <= (18, 10):
        return "late", "Kapanış seansı (18:00–18:10) aktif; yalnızca kapanış fiyatından eşleşme yapılır."
    if not is_half and hm >= (17, 30) and hm <= close_hm:
        return "late", "Seans kapanışına 30 dakikadan az kaldı. Gün içi pozisyon riskini gözden geçirin."
    return "open", "BIST sürekli müzayede seansı açık."


def get_calendar_warning(now: pd.Timestamp | None = None) -> Optional[str]:
    """Tatil/yarım gün takviminin son yılına yaklaşıldığında veya geçildiğinde uyarı döner."""
    now = now or pd.Timestamp.now(TZ)
    if now.year > BIST_CALENDAR_MAX_YEAR:
        return (
            f"BIST tatil/arife takvimi {BIST_CALENDAR_MAX_YEAR} yılına kadar tanımlıdır; "
            f"{now.year} yılı resmi tatilleri için config.py güncellenmelidir."
        )
    if now.year == BIST_CALENDAR_MAX_YEAR and now.month >= 11:
        return (
            f"Yıl sonu yaklaşıyor: BIST tatil/arife takvimi {BIST_CALENDAR_MAX_YEAR} sonuna kadar tanımlıdır; "
            f"{now.year + 1} yılı takvimini kontrol edin."
        )
    return None


def get_user_banned_tickers() -> Tuple[Set[str], str]:
    """Kullanıcının SQLite'ta yönettiği tedbir listesini döndürür; ağ isteği yapmaz."""
    from storage.repository import get_banned_tickers
    tickers, updated_at = get_banned_tickers()
    if updated_at:
        return tickers, f"Kullanıcı listesi (son güncelleme: {updated_at})"
    return tickers, "Kullanıcı listesi (henüz güncellenme tarihi yok)"


def should_show_intraday_close_warning(now: pd.Timestamp | None = None) -> bool:
    """Seans kapanışından son 30 dk önce (normal gün 17:30-18:10, arife 12:10-12:40) uyarı gösterir."""
    now = now or pd.Timestamp.now(TZ)
    state, _ = bist_market_status(now)
    date_str = now.strftime("%Y-%m-%d")
    is_half = date_str in BIST_HALF_DAYS
    warn_start = (12, 10) if is_half else (17, 30)
    close_hm = (12, 40) if is_half else (18, 10)
    hm = (now.hour, now.minute)
    return state in ("open", "late") and warn_start <= hm <= close_hm
