from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Tuple
import pandas as pd
import requests
from config import (
    ISYATIRIM_DAILY_URL, ISYATIRIM_FIELD_MAP, ISYATIRIM_FUND_URL,
    MAX_FUNDAMENTAL_CANDIDATES, MAX_HEAVY_ANALYSIS_CANDIDATES, TZ
)
from data.bist_rules import normalize_ticker
from logger import get_logger

log = get_logger("data.sources")

try:
    import yfinance as yf
    HAS_YFINANCE = True
except Exception as exc:
    yf = None  # type: ignore[assignment]
    HAS_YFINANCE = False
    log.warning("yfinance yüklü değil: %s", exc)

try:
    from tvDatafeed import Interval as TvInterval, TvDatafeed
    HAS_TV_FEED = True
except Exception as exc:
    log.info("tvDatafeed yüklü değil veya başlatılamadı: %s", exc)
    HAS_TV_FEED = False

try:
    from tradingview_ta import Interval as TaInterval, TA_Handler
    HAS_TV_TA = True
except Exception as exc:
    log.info("tradingview_ta yüklü değil: %s", exc)
    HAS_TV_TA = False

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.isyatirim.com.tr/",
}

# Kısa / uzun ömürlü bellek içi önbellekler (boş veya hatalı sonuçlar uzun süre önbelleğe alınmaz)
_CACHE_LOCK = threading.Lock()
_DAILY_CACHE: Dict[Tuple[str, ...], Tuple[float, float, Tuple[Dict[str, pd.DataFrame], List["SourceHealth"]]]] = {}
_SINGLE_CACHE: Dict[str, Tuple[float, dict]] = {}
_FUND_ITEM_CACHE: Dict[str, Tuple[float, dict]] = {}
_FUND_MAP_CACHE: Optional[Tuple[float, Tuple[Dict[str, dict], "SourceHealth"]]] = None


def clear_all_data_caches() -> None:
    with _CACHE_LOCK:
        _DAILY_CACHE.clear()
        _SINGLE_CACHE.clear()
        _FUND_ITEM_CACHE.clear()
        global _FUND_MAP_CACHE
        _FUND_MAP_CACHE = None


@dataclass
class SourceHealth:
    name: str
    ok: bool
    count: int
    last_bar_ts: Optional[str] = None
    age_minutes: Optional[float] = None
    error: Optional[str] = None


def _retry_call(fn: Callable, retries: int = 2, base_delay: float = 0.6):
    last_exc = None
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(base_delay * (2 ** attempt))
    raise last_exc


def normalize_ohlcv(df: Optional[pd.DataFrame]) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        # Level 0 OHLCV veya ticker olabilir; OHLCV sütunlarını bul
        lvl0 = [str(c).capitalize() for c in df.columns.get_level_values(0)]
        if "Close" in lvl0:
            df.columns = df.columns.get_level_values(0)
        else:
            df.columns = df.columns.get_level_values(-1)
    df = df.rename(columns={c: str(c).capitalize() for c in df.columns})
    req = ["Open", "High", "Low", "Close", "Volume"]
    if not all(c in df.columns for c in req):
        return pd.DataFrame()
    df = df[req].dropna(subset=["Close"])
    if df.empty:
        return pd.DataFrame()
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize("UTC").tz_convert(TZ) if df.index.tz is None else df.index.tz_convert(TZ)
    return df[~df.index.duplicated(keep="last")].sort_index()


def _extract_yahoo_ticker_frame(raw: pd.DataFrame, yahoo_symbol: str, chunk_len: int) -> pd.DataFrame:
    """Tek veya çok sembollü yf.download çıktısından ilgili sembolün OHLCV DataFrame'ini çıkarır."""
    if raw is None or raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        lvl0 = raw.columns.get_level_values(0)
        lvl1 = raw.columns.get_level_values(1)
        if yahoo_symbol in lvl0:
            return raw[yahoo_symbol]
        if yahoo_symbol in lvl1:
            return raw.xs(yahoo_symbol, axis=1, level=1)
        if chunk_len == 1:
            return raw
        return pd.DataFrame()
    if chunk_len == 1:
        return raw
    return pd.DataFrame()


def _calc_data_age_minutes(data_map: Dict[str, pd.DataFrame]) -> Tuple[Optional[str], Optional[float]]:
    if not data_map:
        return None, None
    latest = max(df.index[-1] for df in data_map.values() if not df.empty)
    now = pd.Timestamp.now(TZ)
    age_min = max(0.0, (now - latest).total_seconds() / 60.0)
    return latest.strftime("%d.%m.%Y %H:%M"), round(age_min, 1)


def fetch_yahoo_bulk(
    tickers: Iterable[str],
    period: str,
    interval: str,
    min_bars: int = 30,
) -> Tuple[Dict[str, pd.DataFrame], Optional[str]]:
    if not HAS_YFINANCE:
        return {}, "yfinance paketi kurulu değil"
    out: Dict[str, pd.DataFrame] = {}
    t_list = [normalize_ticker(t) for t in tickers if normalize_ticker(t)]
    chunk_errors: List[str] = []
    empty_tickers: List[str] = []

    for i in range(0, len(t_list), 120):
        chunk = t_list[i:i + 120]
        try:
            raw = _retry_call(
                lambda c=chunk: yf.download(
                    [t + ".IS" for t in c],
                    period=period,
                    interval=interval,
                    group_by="ticker",
                    progress=False,
                    threads=True,
                    auto_adjust=False,
                    timeout=14,
                ),
                retries=2,
            )
        except Exception as exc:
            msg = f"Yahoo indirme hatası: {exc}"
            chunk_errors.append(msg)
            log.error(msg)
            continue

        if raw is None or raw.empty:
            chunk_errors.append(f"Yahoo boş yanıt döndürdü ({len(chunk)} sembol)")
            empty_tickers.extend(chunk)
            continue

        for t in chunk:
            try:
                d = _extract_yahoo_ticker_frame(raw, t + ".IS", len(chunk))
                norm = normalize_ohlcv(d)
                if len(norm) >= min_bars:
                    out[t] = norm
                else:
                    empty_tickers.append(t)
            except Exception as exc:
                empty_tickers.append(t)
                log.debug("%s normalize hatası: %s", t, exc)

    err_summary = None
    if chunk_errors or empty_tickers:
        parts = []
        if chunk_errors:
            parts.append(chunk_errors[0])
        if empty_tickers:
            sample = ", ".join(empty_tickers[:5])
            suffix = f" (+{len(empty_tickers) - 5})" if len(empty_tickers) > 5 else ""
            parts.append(f"{len(empty_tickers)} sembolde veri boş/yetersiz ({sample}{suffix})")
        err_summary = " | ".join(parts)
    return out, err_summary


def fetch_tv_history(
    tickers: Iterable[str],
    interval: str = "1d",
    n_bars: int = 260,
    limit: int = MAX_HEAVY_ANALYSIS_CANDIDATES,
    min_bars: int = 30,
) -> Tuple[Dict[str, pd.DataFrame], Optional[str]]:
    if not HAS_TV_FEED:
        return {}, "tvDatafeed kurulu değil"
    t_list = [normalize_ticker(t) for t in tickers if normalize_ticker(t)][:limit]
    if not t_list:
        return {}, None
    out: Dict[str, pd.DataFrame] = {}
    errors: List[str] = []
    try:
        tv = TvDatafeed()
        tv_int = TvInterval.in_15_minute if interval == "15m" else TvInterval.in_daily
    except Exception as exc:
        msg = f"TvDatafeed oturum hatası: {exc}"
        log.warning(msg)
        return {}, msg

    def one(t: str):
        try:
            df = _retry_call(lambda: tv.get_hist(symbol=t, exchange="BIST", interval=tv_int, n_bars=n_bars), retries=1)
            norm = normalize_ohlcv(df)
            if len(norm) >= min_bars:
                return t, norm, None
            return t, None, f"{t}: yetersiz bar ({len(norm)})"
        except Exception as exc:
            return t, None, f"{t}: {exc}"

    with ThreadPoolExecutor(6) as ex:
        for t, res, err in ex.map(one, t_list):
            if res is not None:
                out[t] = res
            elif err:
                errors.append(err)
    err_summary = errors[0] if (errors and not out) else None
    return out, err_summary


def fetch_isyatirim_daily(
    tickers: Iterable[str],
    limit: int = 120,
    min_bars: int = 30,
) -> Tuple[Dict[str, pd.DataFrame], Optional[str]]:
    """İş Yatırım günlük OHLCV çekimi (Uç nokta: DOĞRULANMADI)."""
    out: Dict[str, pd.DataFrame] = {}
    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=400)
    s_str, e_str = start_dt.strftime("%d-%m-%Y"), end_dt.strftime("%d-%m-%Y")
    errors: List[str] = []

    def one(t: str):
        url = f"{ISYATIRIM_DAILY_URL}?hisse={t}&startdate={s_str}&enddate={e_str}"
        try:
            resp = _retry_call(lambda: requests.get(url, headers=HTTP_HEADERS, timeout=6), retries=1)
            resp.raise_for_status()
            payload = resp.json().get("value") or []
            if len(payload) < min_bars:
                return t, None
            rows = []
            for item in payload:
                dt_str = item.get("HGDG_TARIH")
                c = item.get("HGDG_KAPANIS")
                if dt_str and c is not None:
                    rows.append({
                        "Date": pd.to_datetime(dt_str, format="%d-%m-%Y"),
                        "Open": float(item.get("HGDG_AOF") or c),
                        "High": float(item.get("HGDG_MAX") or c),
                        "Low": float(item.get("HGDG_MIN") or c),
                        "Close": float(c),
                        "Volume": float(item.get("HGDG_HACIM") or 0),
                    })
            if len(rows) < min_bars:
                return t, None
            return t, normalize_ohlcv(pd.DataFrame(rows).set_index("Date"))
        except Exception as exc:
            errors.append(f"{t}: {exc}")
            return t, None

    t_list = [normalize_ticker(t) for t in tickers if normalize_ticker(t)][:limit]
    with ThreadPoolExecutor(6) as ex:
        for t, res in ex.map(one, t_list):
            if res is not None and len(res) >= min_bars:
                out[t] = res

    err_summary = errors[0] if (errors and not out) else None
    if err_summary:
        log.warning("İş Yatırım günlük veri hatası: %s", err_summary)
    return out, err_summary


def get_daily_with_health(tickers: Tuple[str, ...]) -> Tuple[Dict[str, pd.DataFrame], List[SourceHealth]]:
    """Tüm evren için günlük veri çeker.
    - Boş/başarısız sonuçlar en fazla 120 sn önbellekte tutulur; sağlıklı sonuçlar 3600 sn tutulur.
    - Yedekler (TradingView ve İş Yatırım) zaman bütçesi kesintisi olmadan paralel çalışır.
    """
    key = tuple(sorted({normalize_ticker(t) for t in tickers if normalize_ticker(t)}))
    now_mono = time.monotonic()
    with _CACHE_LOCK:
        cached = _DAILY_CACHE.get(key)
        if cached is not None:
            ts, ttl, val = cached
            if (now_mono - ts) < ttl:
                return val

    health: List[SourceHealth] = []
    t_list = list(key)

    out, y_err = fetch_yahoo_bulk(t_list, "2y", "1d", min_bars=30)
    ts_str, age = _calc_data_age_minutes(out)
    health.append(SourceHealth("Yahoo Finance (Günlük Toplu)", len(out) > 0, len(out), ts_str, age, y_err))

    missing = [t for t in t_list if t not in out]
    if missing:
        fallback_limit = max(120, len(missing))
        with ThreadPoolExecutor(2) as ex:
            fut_tv = ex.submit(fetch_tv_history, missing, "1d", 500, fallback_limit, 30)
            fut_is = ex.submit(fetch_isyatirim_daily, missing, fallback_limit, 30)
            tv_out, tv_err = fut_tv.result()
            is_out, is_err = fut_is.result()

        # Önce İş Yatırım, ardından TV (tercih sırası TV > İş Yatırım)
        for t, df in is_out.items():
            if t not in out:
                out[t] = df
        for t, df in tv_out.items():
            out[t] = df

        if HAS_TV_FEED:
            ts_tv, age_tv = _calc_data_age_minutes(tv_out)
            health.append(SourceHealth("TradingView (Tamamlayıcı)", len(tv_out) > 0, len(tv_out), ts_tv, age_tv, tv_err))
        ts_is, age_is = _calc_data_age_minutes(is_out)
        health.append(SourceHealth("İş Yatırım (Yedek Günlük)", len(is_out) > 0, len(is_out), ts_is, age_is, is_err))

    # Boş veya çok eksik sonuçlar yalnızca 120 sn önbelleğe alınır; sağlıklı çekim 3600 sn.
    healthy_ratio = (len(out) / len(t_list)) if t_list else 0.0
    ttl = 3600.0 if (len(out) > 0 and healthy_ratio >= 0.5) else 120.0
    result = (out, health)
    with _CACHE_LOCK:
        _DAILY_CACHE[key] = (time.monotonic(), ttl, result)
    return result


def fetch_single_stock_daily(raw_ticker: str) -> dict:
    """Evrende olmayan veya tekil analiz istenen sembol için Yahoo -> TradingView -> İş Yatırım sırasıyla kısa TTL'li çekim yapar."""
    t = normalize_ticker(raw_ticker)
    if not t or len(t) < 3 or len(t) > 6 or not any(ch.isalpha() for ch in t):
        return {
            "ticker": t,
            "df": pd.DataFrame(),
            "source": "-",
            "error": "Geçersiz sembol formatı. BIST kodları 3-6 karakter olmalıdır (örn. THYAO, A1CAP).",
            "status": "invalid",
            "bar_count": 0,
        }

    now_mono = time.monotonic()
    with _CACHE_LOCK:
        cached = _SINGLE_CACHE.get(t)
        if cached is not None and (now_mono - cached[0]) < 180.0:
            return cached[1]

    errors: List[str] = []
    best_df = pd.DataFrame()
    best_src = "-"

    # 1. Yahoo
    y_out, y_err = fetch_yahoo_bulk([t], "2y", "1d", min_bars=1)
    if t in y_out and not y_out[t].empty:
        best_df = y_out[t]
        best_src = "Yahoo Finance"
    elif y_err:
        errors.append(f"Yahoo: {y_err}")

    # 2. TradingView
    if len(best_df) < 80 and HAS_TV_FEED:
        tv_out, tv_err = fetch_tv_history([t], interval="1d", n_bars=500, limit=1, min_bars=1)
        if t in tv_out and len(tv_out[t]) > len(best_df):
            best_df = tv_out[t]
            best_src = "TradingView (Gecikmeli Olabilir)"
        elif tv_err:
            errors.append(f"TradingView: {tv_err}")

    # 3. İş Yatırım
    if len(best_df) < 80:
        is_out, is_err = fetch_isyatirim_daily([t], limit=1, min_bars=1)
        if t in is_out and len(is_out[t]) > len(best_df):
            best_df = is_out[t]
            best_src = "İş Yatırım (DOĞRULANMADI)"
        elif is_err:
            errors.append(f"İş Yatırım: {is_err}")

    n_bars = len(best_df)
    if n_bars == 0:
        res = {
            "ticker": t,
            "df": best_df,
            "source": "-",
            "error": " | ".join(errors) if errors else "Kaynaklar bu sembol için veri döndürmedi (sembol geçersiz olabilir).",
            "status": "no_data",
            "bar_count": 0,
        }
    elif n_bars < 80:
        res = {
            "ticker": t,
            "df": best_df,
            "source": best_src,
            "error": f"Yalnızca {n_bars} günlük veri var, tam Swing puanlaması için en az 80 gün gerekli.",
            "status": "insufficient",
            "bar_count": n_bars,
        }
    else:
        res = {
            "ticker": t,
            "df": best_df,
            "source": best_src,
            "error": None,
            "status": "ok",
            "bar_count": n_bars,
        }

    ttl_ok = res["status"] == "ok"
    if ttl_ok:
        with _CACHE_LOCK:
            _SINGLE_CACHE[t] = (time.monotonic(), res)
    return res


def get_intraday_with_health(tickers: Tuple[str, ...]) -> Tuple[Dict[str, pd.DataFrame], SourceHealth]:
    t_list = [normalize_ticker(t) for t in tickers if normalize_ticker(t)][:MAX_HEAVY_ANALYSIS_CANDIDATES]
    out: Dict[str, pd.DataFrame] = {}
    err = None
    if HAS_TV_FEED:
        tv_out, err = fetch_tv_history(t_list, interval="15m", n_bars=200, limit=MAX_HEAVY_ANALYSIS_CANDIDATES)
        out.update(tv_out)
    missing = [t for t in t_list if t not in out]
    if missing:
        y_out, y_err = fetch_yahoo_bulk(missing, "5d", "15m")
        out.update(y_out)
        err = err or y_err
    ts_str, age = _calc_data_age_minutes(out)
    return out, SourceHealth("15 Dk Grafik Motoru", len(out) > 0, len(out), ts_str, age, err)


def get_tv_realtime_snapshot(tickers: Tuple[str, ...]) -> Tuple[Dict[str, float], str, Optional[str]]:
    """TradingView anlık/gecikmeli fiyat özeti (BIST verisi genellikle gecikmelidir - DOĞRULANMADI)."""
    fetched_at = pd.Timestamp.now(TZ).strftime("%H:%M")
    if not HAS_TV_TA or not tickers:
        return {}, fetched_at, "tradingview-ta devre dışı"

    def one(t: str):
        try:
            handler = TA_Handler(symbol=t, screener="turkey", exchange="BIST", interval=TaInterval.INTERVAL_15_MINUTES)
            ind = handler.get_analysis().indicators
            close_p = ind.get("close")
            if close_p is not None and float(close_p) > 0:
                return t, float(close_p)
        except Exception as exc:
            log.debug("TV snapshot hatası (%s): %s", t, exc)
        return t, None

    snaps: Dict[str, float] = {}
    with ThreadPoolExecutor(8) as ex:
        for t, price in ex.map(one, list(tickers)[:MAX_HEAVY_ANALYSIS_CANDIDATES]):
            if price is not None:
                snaps[t] = price
    return snaps, fetched_at, None


def _extract_mapped_field(item: dict, field_key: str):
    for candidate in ISYATIRIM_FIELD_MAP.get(field_key, []):
        if candidate in item and item[candidate] is not None:
            return item[candidate]
    return None


def fetch_isyatirim_fundamental_map() -> Tuple[Dict[str, dict], SourceHealth]:
    """İş Yatırım bilanço tablosu (Uç nokta ve alan adları: DOĞRULANMADI)."""
    global _FUND_MAP_CACHE
    now_mono = time.monotonic()
    with _CACHE_LOCK:
        if _FUND_MAP_CACHE is not None and (now_mono - _FUND_MAP_CACHE[0]) < 43200.0:
            return _FUND_MAP_CACHE[1]

    fmap: Dict[str, dict] = {}
    try:
        resp = _retry_call(lambda: requests.get(ISYATIRIM_FUND_URL, headers=HTTP_HEADERS, timeout=8), retries=2)
        resp.raise_for_status()
        items = resp.json().get("value") or []
        for item in items:
            code_raw = _extract_mapped_field(item, "code")
            if not code_raw:
                continue
            code = normalize_ticker(str(code_raw))
            roe = _extract_mapped_field(item, "returnOnEquity")
            pm = _extract_mapped_field(item, "profitMargins")
            eg = _extract_mapped_field(item, "earningsGrowth")
            fmap[code] = {
                "sector": _extract_mapped_field(item, "sector") or "",
                "trailingPE": _extract_mapped_field(item, "trailingPE"),
                "priceToBook": _extract_mapped_field(item, "priceToBook"),
                "returnOnEquity": (float(roe) / 100.0) if isinstance(roe, (int, float)) else None,
                "profitMargins": (float(pm) / 100.0) if isinstance(pm, (int, float)) else None,
                "earningsGrowth": (float(eg) / 100.0) if isinstance(eg, (int, float)) else None,
                "debtToEquity": _extract_mapped_field(item, "debtToEquity"),
                "_source": "İş Yatırım (DOĞRULANMADI Uç Nokta)",
            }
        res = (fmap, SourceHealth("İş Yatırım Bilanço", len(fmap) > 0, len(fmap), pd.Timestamp.now(TZ).strftime("%H:%M"), 0.0))
        if fmap:
            with _CACHE_LOCK:
                _FUND_MAP_CACHE = (time.monotonic(), res)
        return res
    except Exception as exc:
        msg = f"İş Yatırım bilanço erişim hatası: {exc}"
        log.warning(msg)
        return {}, SourceHealth("İş Yatırım Bilanço", False, 0, error=msg)


def get_fundamentals_with_health(tickers: Tuple[str, ...]) -> Tuple[Dict[str, dict], SourceHealth]:
    """Hisse bazlı bilanço önbelleği (aday listesi değişse bile önceki bilançolar korunur)."""
    is_map, health = fetch_isyatirim_fundamental_map()
    target = [normalize_ticker(t) for t in tickers if normalize_ticker(t)][:MAX_FUNDAMENTAL_CANDIDATES]
    now_mono = time.monotonic()

    def one(t: str):
        with _CACHE_LOCK:
            cached = _FUND_ITEM_CACHE.get(t)
            if cached is not None and (now_mono - cached[0]) < 43200.0:
                return t, cached[1]

        base = dict(is_map.get(t, {}))
        valid = [k for k in ("trailingPE", "priceToBook", "returnOnEquity", "profitMargins", "debtToEquity") if base.get(k) is not None]
        if len(valid) >= 3:
            with _CACHE_LOCK:
                _FUND_ITEM_CACHE[t] = (time.monotonic(), base)
            return t, base
        if HAS_YFINANCE:
            try:
                yinfo = yf.Ticker(t + ".IS").info or {}
                for k in ("sector", "industry", "trailingPE", "priceToBook", "returnOnEquity", "profitMargins", "earningsGrowth", "debtToEquity"):
                    if base.get(k) in (None, ""):
                        base[k] = yinfo.get(k)
                if yinfo.get("debtToEquity") is not None and is_map.get(t, {}).get("debtToEquity") is None:
                    base["_source"] = "Yahoo Finance"
                elif not base.get("_source") and any(base.get(k) is not None for k in ("trailingPE", "priceToBook", "returnOnEquity")):
                    base["_source"] = "Yahoo Finance"
            except Exception as exc:
                log.debug("Yahoo bilanço hatası (%s): %s", t, exc)

        if any(base.get(k) is not None for k in ("trailingPE", "priceToBook", "returnOnEquity", "profitMargins")):
            with _CACHE_LOCK:
                _FUND_ITEM_CACHE[t] = (time.monotonic(), base)
        return t, base

    with ThreadPoolExecutor(8) as ex:
        res = dict(ex.map(one, target))
    return res, health
