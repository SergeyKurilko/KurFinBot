import hashlib
import hmac
import json
import logging
import time
from typing import Any
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import config
from database.database import get_db_session
from database.models import User
from repository.user_repo import UserRepository

logger = logging.getLogger(__name__)

router = APIRouter()

INIT_DATA_HEADER = "X-Telegram-Init-Data"
INIT_DATA_MAX_AGE_SECONDS = 24 * 60 * 60
INIT_DATA_MAX_FUTURE_SKEW_SECONDS = 5 * 60


class InitDataError(ValueError):
    """Данные Telegram WebApp отсутствуют, повреждены, устарели или не прошли проверку подписи."""


def _derive_secret_key(bot_token: str) -> bytes:
    """Ключ для проверки подписи initData согласно документации Telegram."""
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()


def _parse_init_data(init_data: str) -> dict[str, str]:
    """Разбирает initData в словарь, отклоняя пустые строки, мусор и дубли полей."""
    if not isinstance(init_data, str) or not init_data:
        raise InitDataError("initData is empty")

    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError as e:
        raise InitDataError(f"Malformed initData: {e}") from e

    data: dict[str, str] = {}
    for key, value in pairs:
        if key in data:
            raise InitDataError(f"Duplicate field in initData: {key}")
        data[key] = value
    return data


def verify_telegram_init_data(
    init_data: str,
    *,
    bot_token: str | None = None,
    max_age_seconds: int | None = INIT_DATA_MAX_AGE_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """
    Проверяет подпись данных Telegram WebApp и возвращает данные пользователя.

    Алгоритм: https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
    secret_key = HMAC_SHA256(key="WebAppData", msg=bot_token)
    hash = HMAC_SHA256(secret_key, data_check_string), где data_check_string —
    все поля кроме hash, отсортированные по имени и склеенные через "\\n" как key=value.

    Бросает InitDataError (наследник ValueError), если данные невалидны или устарели.
    """
    data = _parse_init_data(init_data)

    received_hash = data.pop("hash", None)
    if not received_hash:
        raise InitDataError("Missing required field: hash")

    auth_date_raw = data.get("auth_date")
    if not auth_date_raw:
        raise InitDataError("Missing required field: auth_date")
    try:
        auth_date = int(auth_date_raw)
    except ValueError as e:
        raise InitDataError("Invalid auth_date") from e

    user_raw = data.get("user")
    if not user_raw:
        raise InitDataError("Missing required field: user")
    try:
        user_data = json.loads(user_raw)
    except json.JSONDecodeError as e:
        raise InitDataError("Invalid user field") from e
    if not isinstance(user_data, dict) or not isinstance(user_data.get("id"), int):
        raise InitDataError("Missing user id")

    token = bot_token if bot_token is not None else config.token
    data_check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    calculated_hash = hmac.new(
        _derive_secret_key(token),
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
        raise InitDataError("Invalid hash")

    current_time = time.time() if now is None else now
    if max_age_seconds is not None and current_time - auth_date > max_age_seconds:
        raise InitDataError("Data is too old")
    if auth_date - current_time > INIT_DATA_MAX_FUTURE_SKEW_SECONDS:
        raise InitDataError("auth_date is in the future")

    return {
        "id": user_data["id"],
        "first_name": user_data.get("first_name"),
        "last_name": user_data.get("last_name"),
        "username": user_data.get("username"),
        "language_code": user_data.get("language_code"),
        "auth_date": auth_date,
        "query_id": data.get("query_id"),
    }


async def get_current_user(
    init_data: str = Header(..., alias=INIT_DATA_HEADER),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    """
    FastAPI-зависимость: проверяет подпись initData и возвращает пользователя из БД.

    401 — данные Telegram WebApp невалидны или устарели;
    403 — пользователь не входит в allowlist (START_USERS).
    """
    try:
        telegram_user = verify_telegram_init_data(init_data)
    except InitDataError as e:
        logger.warning("Отклонены данные Telegram WebApp: %s", e)
        raise HTTPException(
            status_code=401, detail="Invalid Telegram init data"
        ) from e

    user = await UserRepository(session).get_by_telegram_id(telegram_user["id"])
    if user is None:
        logger.warning(
            "Отклонён вход пользователю вне allowlist: telegram_id=%s",
            telegram_user["id"],
        )
        raise HTTPException(status_code=403, detail="User is not allowed")
    return user


@router.post("/verify")
async def verify_user(user: User = Depends(get_current_user)):
    """Верификация пользователя по данным из Telegram WebApp."""
    return {
        "status": "ok",
        "user": {
            "id": user.id,
            "telegram_id": user.id,
            "username": user.username,
            "is_boss": getattr(user, "is_boss", False),
        },
    }
