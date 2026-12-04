from __future__ import annotations
import os
import re
import requests
from logger import get_logger

log = get_logger("notifier")
_BOT_TOKEN_RE = re.compile(r"bot[0-9]+:[A-Za-z0-9_-]+")


def sanitize_telegram_error(text: str, token: str = "") -> str:
    """Hata mesajlarından ve loglardan Telegram bot token bilgisini temizler."""
    cleaned = str(text or "")
    if token:
        cleaned = cleaned.replace(token, "***")
    cleaned = _BOT_TOKEN_RE.sub("bot***", cleaned)
    return cleaned


def _get_secret(key: str) -> str:
    try:
        import streamlit as st
        if key in st.secrets:
            return str(st.secrets[key])
    except Exception:
        pass
    return os.getenv(key, "")


def send_telegram_alert(message: str) -> tuple[bool, str]:
    token = _get_secret("TELEGRAM_BOT_TOKEN")
    chat_id = _get_secret("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False, "Telegram anahtarları (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) tanımlı değil."
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"},
            timeout=6,
        )
        resp.raise_for_status()
        return True, "Telegram bildirimi gönderildi."
    except Exception as exc:
        safe_err = sanitize_telegram_error(str(exc), token)
        log.error("Telegram gönderim hatası: %s", safe_err)
        return False, f"Telegram hatası: {safe_err}"
