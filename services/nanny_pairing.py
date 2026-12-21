"""Ключ привязки StrictNanny: одноразовый код + публичный адрес сервера.

Ключ имеет вид ``SN1.<base64url(JSON {"code": "...", "url": "https://..."})>``.
Бот и Mini App показывают его родителю; клиент разбирает ключ сам и берёт
адрес сервера оттуда, поэтому ``--server`` вручную указывать не нужно.
Формат должен совпадать с ``strictnanny/pairing.py`` в WinStrictNanny.
"""
from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass

PAIRING_KEY_PREFIX = "SN1."
MAX_KEY_LENGTH = 4096


@dataclass(frozen=True)
class PairingKeyData:
    code: str
    url: str


def normalize_server_url(value: str) -> str:
    """Нормализует публичный адрес сервера (webapp_url): схема, без хвостового ``/``."""
    url = (value or "").strip()
    if not url:
        raise ValueError("Не указан адрес сервера (WEBAPP_URL)")
    if "://" not in url:
        url = "https://" + url
    scheme, rest = url.split("://", 1)
    scheme = scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("Адрес сервера должен начинаться с http:// или https://")
    if not rest.split("/", 1)[0]:
        raise ValueError("Некорректный адрес сервера")
    return f"{scheme}://{rest}".rstrip("/")


def encode_pairing_key(code: str, server_url: str) -> str:
    """Собирает ключ привязки: 8-символьный код + адрес сервера."""
    clean_code = (code or "").strip().upper()
    if not clean_code:
        raise ValueError("Пустой код привязки")
    url = normalize_server_url(server_url)
    raw = json.dumps(
        {"code": clean_code, "url": url},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return PAIRING_KEY_PREFIX + token


def decode_pairing_key(key: str) -> PairingKeyData:
    """Разбирает ключ ``SN1....``; используется в тестах и диагностике."""
    text = (key or "").strip()
    if len(text) > MAX_KEY_LENGTH:
        raise ValueError("Ключ привязки слишком длинный")
    if text[:4].upper() != PAIRING_KEY_PREFIX:
        raise ValueError("Ключ привязки должен начинаться с SN1.")
    payload = text[4:].strip()
    if not payload:
        raise ValueError("Ключ привязки пуст")
    try:
        padded = payload + "=" * (-len(payload) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error):
        raise ValueError("Не удалось разобрать ключ привязки") from None
    if not isinstance(data, dict):
        raise ValueError("Неверный формат ключа привязки")
    code = data.get("code")
    url = data.get("url")
    if not isinstance(code, str) or not code.strip() or len(code.strip()) > 32:
        raise ValueError("В ключе нет корректного кода привязки")
    if not isinstance(url, str) or not url.strip():
        raise ValueError("В ключе нет адреса сервера")
    return PairingKeyData(code=code.strip().upper(), url=normalize_server_url(url))
