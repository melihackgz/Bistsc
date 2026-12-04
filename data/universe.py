from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from typing import List, Set
import requests
from config import BIGPARA_UNIVERSE_URL, ISYATIRIM_FIELD_MAP, ISYATIRIM_FUND_URL
from data.bist_rules import normalize_ticker
from logger import get_logger

log = get_logger("universe")
UNIVERSE_FILE = Path(__file__).resolve().parent.parent / "hisseler.txt"


@dataclass
class UniverseLoadResult:
    tickers: List[str]
    source: str
    warning: str | None = None


def _is_valid_bist_code(code: str) -> bool:
    return bool(code) and code.isalnum() and any(ch.isalpha() for ch in code) and 3 <= len(code) <= 6


def load_universe(extra_tickers: Set[str] | None = None) -> UniverseLoadResult:
    """hisseler.txt dosyasını okur (rakamlı kodlar dahil); varsa SQLite kullanıcı listesini de ekler."""
    extra = {normalize_ticker(t) for t in (extra_tickers or set()) if _is_valid_bist_code(normalize_ticker(t))}
    if UNIVERSE_FILE.exists():
        try:
            raw = UNIVERSE_FILE.read_text(encoding="utf-8").upper().split()
            cleaned = {normalize_ticker(t) for t in raw}
            valid = sorted(t for t in cleaned if _is_valid_bist_code(t))
            if len(valid) >= 50:
                merged = sorted(set(valid) | extra)
                src = f"hisseler.txt ({len(valid)} sembol)" + (f" + {len(extra)} kullanıcı" if extra else "")
                return UniverseLoadResult(tickers=merged, source=src)
            warn = f"hisseler.txt dosyasında yalnızca {len(valid)} geçerli sembol bulundu (beklenen >=50)."
            log.warning(warn)
        except Exception as exc:
            warn = f"hisseler.txt okunamadı: {exc}"
            log.error(warn)
    else:
        warn = "hisseler.txt dosyası bulunamadı. Otomatik güncelleme veya 16 hisseli acil yedek liste kullanılacak."
        log.warning(warn)

    fallback = sorted({
        "AKBNK", "ARCLK", "ASELS", "BIMAS", "EREGL", "FROTO", "GARAN", "ISCTR",
        "KCHOL", "SAHOL", "SISE", "TCELL", "THYAO", "TOASO", "TUPRS", "YKBNK",
    } | extra)
    return UniverseLoadResult(tickers=fallback, source="Acil Yedek Liste (16 sembol)", warning=warn)


def _fetch_universe_isyatirim() -> Set[str]:
    """İş Yatırım uç noktasından BIST kodlarını çeker (DOĞRULANMADI)."""
    resp = requests.get(ISYATIRIM_FUND_URL, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
    resp.raise_for_status()
    items = resp.json().get("value") or []
    codes: Set[str] = set()
    for it in items:
        for key in ISYATIRIM_FIELD_MAP["code"]:
            val = it.get(key)
            if val and isinstance(val, str):
                code = normalize_ticker(val)
                if _is_valid_bist_code(code):
                    codes.add(code)
                    break
    return codes


def _fetch_universe_bigpara() -> Set[str]:
    """Alternatif BIST hisse listesi uç noktası (DOĞRULANMADI)."""
    resp = requests.get(BIGPARA_UNIVERSE_URL, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
    resp.raise_for_status()
    payload = resp.json()
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return set()
    codes: Set[str] = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        raw = it.get("kod") or it.get("code") or it.get("symbol") or ""
        code = normalize_ticker(str(raw))
        if _is_valid_bist_code(code):
            codes.add(code)
    return codes


def refresh_universe_from_web() -> tuple[bool, str]:
    """Birincil (İş Yatırım) ve ikincil (Bigpara) kaynaklardan evreni günceller (her ikisi de DOĞRULANMADI)."""
    errors: List[str] = []
    for label, fn in [("İş Yatırım", _fetch_universe_isyatirim), ("Bigpara Yedek", _fetch_universe_bigpara)]:
        try:
            codes = fn()
            if len(codes) >= 100:
                sorted_codes = sorted(codes)
                UNIVERSE_FILE.write_text("\n".join(sorted_codes) + "\n", encoding="utf-8")
                log.info("Evren güncellendi (%s): %d hisse", label, len(sorted_codes))
                return True, f"{len(sorted_codes)} BIST hissesi ({label}) hisseler.txt dosyasına kaydedildi."
            errors.append(f"{label}: yetersiz kod ({len(codes)})")
        except Exception as exc:
            errors.append(f"{label}: {exc}")
            log.warning("Evren güncelleme hatası (%s): %s", label, exc)
    return False, "Evren güncelleme başarısız: " + " | ".join(errors)
