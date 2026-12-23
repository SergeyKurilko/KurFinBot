"""
Родительский API StrictNanny (для Mini App; бот вызывает те же сервисы напрямую).

Авторизация: `X-Telegram-Init-Data` + роль босса (`User.is_boss`).
"""
import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import config
from database.database import get_db_session
from database.models import User
from database.nanny_models import NannyDevice
from services.nanny_pairing import encode_pairing_key, normalize_server_url
from services.nanny_service import (
    COMMAND_RESTART_AGENT,
    COMMAND_SCREENSHOT_NOW,
    PAIRING_TTL_MINUTES,
    NannyNotFoundError,
    NannyService,
)
from webapp.api.auth import get_current_user
from webapp.api.nanny_schemas import (
    DeviceSettingsUpdate,
    PauseRequest,
    RuleIn,
    RuleUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter()


async def require_boss(user: User = Depends(get_current_user)) -> User:
    if not getattr(user, "is_boss", False):
        raise HTTPException(status_code=403, detail="Access denied. Only for bosses")
    return user


def _device_not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Устройство не найдено")


async def _get_device(
    service: NannyService, owner_user_id: int, device_id: int
) -> NannyDevice:
    try:
        return await service.get_device_for_owner(owner_user_id, device_id)
    except NannyNotFoundError:
        raise _device_not_found()


# ---------- Пейринг и устройства ----------


@router.post("/pairing-code")
async def create_pairing_code(
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    """Одноразовый ключ привязки ПК учащегося (живёт 15 минут).

    ``key`` = код + публичный адрес сервера (``WEBAPP_URL``), клиент берёт URL из ключа.
    """
    code, expires_at = await NannyService(session).create_pairing_code(user.id)
    server_url = normalize_server_url(config.webapp_url)
    return {
        "status": "ok",
        "code": code,
        "key": encode_pairing_key(code, server_url),
        "server_url": server_url,
        "expires_at": expires_at.isoformat(),
        "ttl_minutes": PAIRING_TTL_MINUTES,
    }


@router.get("/devices")
async def list_devices(
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    devices = await service.list_devices(user.id)
    return {
        "status": "ok",
        "devices": [service.device_summary(device) for device in devices],
    }


@router.get("/devices/{device_id}")
async def get_device(
    device_id: int,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    return {"status": "ok", "device": service.device_summary(device)}


@router.post("/devices/{device_id}/pause")
async def pause_device(
    device_id: int,
    payload: PauseRequest,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    """minutes=null — выключить наблюдение до ручного включения."""
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    await service.pause_device(device, payload.minutes)
    return {"status": "ok", "device": service.device_summary(device)}


@router.post("/devices/{device_id}/resume")
async def resume_device(
    device_id: int,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    await service.resume_device(device)
    return {"status": "ok", "device": service.device_summary(device)}


@router.post("/devices/{device_id}/screenshot")
async def request_screenshot(
    device_id: int,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    """Команда агенту «снять экран сейчас» — фото придёт в Telegram, на сервере не хранится."""
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    command = await service.enqueue_command(device, COMMAND_SCREENSHOT_NOW)
    return {"status": "ok", "command_id": command.id}


@router.post("/devices/{device_id}/restart-agent")
async def restart_agent(
    device_id: int,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    command = await service.enqueue_command(device, COMMAND_RESTART_AGENT)
    return {"status": "ok", "command_id": command.id}


@router.delete("/devices/{device_id}")
async def delete_device(
    device_id: int,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    """Отвязывает ПК: правила, события, команды и активные коды привязки удаляются."""
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    await service.delete_device(device, user.id)
    return {"status": "ok"}


@router.get("/devices/{device_id}/settings")
async def get_device_settings(
    device_id: int,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    return {
        "status": "ok",
        "settings": service.get_effective_settings(device),
        "config_version": device.config_version,
    }


@router.put("/devices/{device_id}/settings")
async def update_device_settings(
    device_id: int,
    payload: DeviceSettingsUpdate,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    settings = await service.update_device_settings(
        device,
        payload.model_dump(exclude_unset=True, exclude_none=True),
    )
    return {
        "status": "ok",
        "settings": settings,
        "config_version": device.config_version,
        "device": service.device_summary(device),
    }


@router.get("/devices/{device_id}/report")
async def daily_report(
    device_id: int,
    date: str | None = Query(None, description="День в МСК, YYYY-MM-DD"),
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    """Сводка за день: агрегаты по событиям, без скриншотов и содержимого событий."""
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    day = None
    if date:
        try:
            day = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")
    report = await service.build_daily_report(device, day)
    report["device_id"] = device.id
    report["device_name"] = device.name
    return {"status": "ok", "report": report}


# ---------- Правила ----------


@router.get("/devices/{device_id}/rules")
async def list_rules(
    device_id: int,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    rules = await service.list_rules(device.id)
    return {"status": "ok", "rules": [service.rule_to_dict(rule) for rule in rules]}


@router.post("/devices/{device_id}/rules")
async def create_rule(
    device_id: int,
    payload: RuleIn,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    rule = await service.create_rule(device, payload.model_dump())
    return {"status": "ok", "rule": service.rule_to_dict(rule)}


@router.put("/devices/{device_id}/rules/{rule_id}")
async def update_rule(
    device_id: int,
    rule_id: int,
    payload: RuleUpdate,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    try:
        rule = await service.get_rule_for_device(device, rule_id)
    except NannyNotFoundError:
        raise HTTPException(status_code=404, detail="Правило не найдено")
    rule = await service.update_rule(
        device, rule, payload.model_dump(exclude_unset=True)
    )
    return {"status": "ok", "rule": service.rule_to_dict(rule)}


@router.delete("/devices/{device_id}/rules/{rule_id}")
async def delete_rule(
    device_id: int,
    rule_id: int,
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)
    try:
        rule = await service.get_rule_for_device(device, rule_id)
    except NannyNotFoundError:
        raise HTTPException(status_code=404, detail="Правило не найдено")
    await service.delete_rule(device, rule)
    return {"status": "ok"}


# ---------- Журнал событий ----------


@router.get("/devices/{device_id}/events")
async def list_events(
    device_id: int,
    date: str | None = Query(None, description="День в МСК, YYYY-MM-DD"),
    rule_id: int | None = Query(None, ge=1),
    severity: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(require_boss),
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    device = await _get_device(service, user.id, device_id)

    date_from = date_to = None
    if date:
        try:
            day = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")
        date_from = day
        date_to = day + timedelta(days=1)

    items, total = await service.list_events(
        device.id,
        date_from=date_from,
        date_to=date_to,
        rule_id=rule_id,
        severity=severity,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "ok",
        "total": total,
        "events": [service.event_to_dict(item) for item in items],
    }
