"""Notifications Telegram minimales, sans dépendance externe.

Les alertes sont optionnelles : si les variables ne sont pas configurées,
les fonctions ne font rien et ne lèvent jamais. Un échec réseau ne doit pas
faire échouer un run de trading.
"""
from __future__ import annotations

import urllib.parse
import urllib.request

from .env import env, load_env


def configured() -> bool:
    load_env()
    return bool(env("MERIDIAN_TELEGRAM_BOT_TOKEN") and env("MERIDIAN_TELEGRAM_CHAT_ID"))


def send(text: str, timeout: float = 10.0) -> bool:
    """Envoie un message Telegram. Retourne False si non configuré/échec."""
    load_env()
    token = env("MERIDIAN_TELEGRAM_BOT_TOKEN")
    chat_id = env("MERIDIAN_TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": text[:3900],
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        with urllib.request.urlopen(url, data=payload, timeout=timeout) as response:
            return 200 <= int(response.status) < 300
    except Exception:
        return False


def notify(kind: str, message: str) -> bool:
    return send(f"Meridian [{kind}] {message}")
