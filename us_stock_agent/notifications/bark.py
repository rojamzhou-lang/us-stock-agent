"""Lightweight Bark (iOS push) client using only stdlib + requests."""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)


def normalize_bark_url(raw: str) -> str:
    """Normalize a Bark key or copy-pasted Bark URL into '<scheme>://<host>/<key>'."""
    cleaned = raw.strip()
    if "://" not in cleaned:
        key = cleaned.strip("/").split("/")[0]
        return f"https://api.day.app/{key}"
    parsed = urlparse(cleaned)
    parts = [seg for seg in parsed.path.split("/") if seg]
    key = parts[0] if parts else ""
    if not key:
        return cleaned.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}/{key}"


def send_bark_message(
    bark_url: str,
    title: str,
    body: str,
    *,
    group: str = "USStockAgent",
    sound: str = "bell",
    url: str = "",
    level: str = "",
) -> bool:
    """Send a push notification via Bark HTTP API."""
    if not bark_url or not bark_url.strip():
        return False
    endpoint = normalize_bark_url(bark_url)
    payload: dict[str, object] = {
        "title": title,
        "body": body[:1200],
        "group": group,
    }
    if sound:
        payload["sound"] = sound
    if url:
        payload["url"] = url
    if level:
        payload["level"] = level
    try:
        resp = requests.post(endpoint, json=payload, timeout=15)
        resp.raise_for_status()
        logger.info("Sent Bark notification successfully.")
        return True
    except Exception as exc:
        logger.warning("Failed to send Bark notification: %s", exc)
        return False
