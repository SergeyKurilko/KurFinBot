"""
API для Windows-агента StrictNanny.

Авторизация: `Authorization: Bearer <device_token>` (токен выдаётся один раз при
пейринге, в БД хранится только его sha256).
"""
import asyncio
import logging
import time

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from database.database import get_db_session
from database.nanny_models import NannyDevice
from services.nanny_notifier import (
    DeliveryJob,
    NannyNotifier,
    format_event_caption,
    format_online_again,
)
from services.nanny_service import NannyError, NannyPairingError, NannyService
from utils.time_utils import now_msk
from webapp.api.nanny_schemas import (
    CommandAckIn,
    HeartbeatIn,
    NannyEventIn,
    PairRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_SCREENSHOT_BYTES = 6 * 1024 * 1024
NOTIFY_WAIT_SECONDS = 15.0
COMMAND_LONG_POLL_MAX_SECONDS = 25.0
COMMAND_POLL_INTERVAL_SECONDS = 0.5
JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def get_notifier(request: Request) -> NannyNotifier:
    notifier = getattr(request.app.state, "nanny_notifier", None)
    if notifier is None:
        raise HTTPException(status_code=503, detail="Notifier is not running")
    return notifier


async def get_current_device(
    authorization: str | None = Header(None, alias="Authorization"),
    session: AsyncSession = Depends(get_db_session),
) -> NannyDevice:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail="Missing device token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    device = await NannyService(session).authenticate_device(token)
    if device is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid device token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return device


async def _read_screenshot(upload: UploadFile) -> bytes:
    chunks = bytearray()
    while True:
        chunk = await upload.read(64 * 1024)
        if not chunk:
            break
        chunks.extend(chunk)
        if len(chunks) > MAX_SCREENSHOT_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Screenshot is larger than {MAX_SCREENSHOT_BYTES // (1024 * 1024)} MB",
            )
    return bytes(chunks)


def _is_supported_image(data: bytes) -> bool:
    return data.startswith(JPEG_MAGIC) or data.startswith(PNG_MAGIC)


@router.post("/pair")
async def pair_device(
    payload: PairRequest,
    session: AsyncSession = Depends(get_db_session),
):
    service = NannyService(session)
    try:
        device, token = await service.pair_device(
            payload.code,
            name=payload.name,
            hostname=payload.hostname,
            os=payload.os,
            agent_version=payload.agent_version,
        )
    except NannyPairingError as e:
        raise HTTPException(status_code=400, detail=str(e))

    logger.info(
        "StrictNanny: устройство %s (id=%s) привязано к пользователю %s",
        device.name,
        device.id,
        device.owner_user_id,
    )
    return {
        "status": "ok",
        "device_id": device.id,
        "device_token": token,
        "config_version": device.config_version,
        "server_time": now_msk().isoformat(),
    }


@router.post("/heartbeat")
async def heartbeat(
    payload: HeartbeatIn,
    device: NannyDevice = Depends(get_current_device),
    session: AsyncSession = Depends(get_db_session),
    notifier: NannyNotifier = Depends(get_notifier),
):
    service = NannyService(session)
    result = await service.heartbeat(
        device,
        status=payload.status,
        current_window=payload.current_window,
        current_process=payload.current_process,
        agent_version=payload.agent_version,
        client_config_version=payload.config_version,
        clock_skew_s=payload.clock_skew_s,
    )
    was_offline = result.pop("was_offline", False)
    clock_skew_event = result.pop("clock_skew_event", None)

    if was_offline:
        try:
            notifier.submit(
                DeliveryJob(
                    chat_id=device.owner_user_id,
                    text=format_online_again(device.name),
                )
            )
        except RuntimeError:
            logger.warning("Не удалось поставить уведомление о возврате в очередь")

    result["clock_skew_event_id"] = (
        clock_skew_event.id if clock_skew_event is not None else None
    )
    if clock_skew_event is not None and clock_skew_event.notify:
        try:
            future = notifier.submit(
                DeliveryJob(
                    chat_id=device.owner_user_id,
                    text=format_event_caption(device.name, clock_skew_event),
                    event_id=clock_skew_event.id,
                )
            )
        except RuntimeError:
            future = None
            logger.warning(
                "Нотификатор остановлен, событие %s не отправлено",
                clock_skew_event.id,
            )
        if future is not None:
            try:
                await asyncio.wait_for(
                    asyncio.shield(future), timeout=NOTIFY_WAIT_SECONDS
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Доставка события %s в Telegram не уложилась в %s с",
                    clock_skew_event.id,
                    NOTIFY_WAIT_SECONDS,
                )

    result["status"] = "ok"
    return result


@router.get("/config")
async def get_config(
    version: int = Query(0, ge=0),
    device: NannyDevice = Depends(get_current_device),
    session: AsyncSession = Depends(get_db_session),
):
    if version == device.config_version:
        return {
            "changed": False,
            "version": device.config_version,
            "server_time": now_msk().isoformat(),
        }
    return await NannyService(session).build_config(device)


@router.get("/commands")
async def get_commands(
    after_id: int = Query(0, ge=0),
    wait: float = Query(0.0, ge=0, le=COMMAND_LONG_POLL_MAX_SECONDS),
    device: NannyDevice = Depends(get_current_device),
    session: AsyncSession = Depends(get_db_session),
):
    device_id = device.id
    service = NannyService(session)
    deadline = time.monotonic() + wait

    commands = await service.take_pending_commands(device_id, after_id=after_id)
    while not commands and time.monotonic() < deadline:
        # закрываем читающую транзакцию, чтобы увидеть только что созданные команды
        await session.rollback()
        sleep_for = min(
            COMMAND_POLL_INTERVAL_SECONDS, max(0.0, deadline - time.monotonic())
        )
        await asyncio.sleep(sleep_for)
        commands = await service.take_pending_commands(device_id, after_id=after_id)

    return {
        "status": "ok",
        "commands": [service.command_to_dict(c) for c in commands],
        "server_time": now_msk().isoformat(),
    }


@router.post("/commands/{command_id}/ack")
async def ack_command(
    command_id: int,
    payload: CommandAckIn,
    device: NannyDevice = Depends(get_current_device),
    session: AsyncSession = Depends(get_db_session),
):
    command = await NannyService(session).ack_command(
        device, command_id, payload.status, payload.result
    )
    if command is None:
        raise HTTPException(status_code=404, detail="Command not found")
    return {"status": "ok", "command_id": command.id, "command_status": command.status}


@router.post("/report")
async def report_event(
    event: str = Form(..., description="JSON события"),
    screenshot: UploadFile | None = File(None),
    device: NannyDevice = Depends(get_current_device),
    session: AsyncSession = Depends(get_db_session),
    notifier: NannyNotifier = Depends(get_notifier),
):
    try:
        payload = NannyEventIn.model_validate_json(event)
    except ValidationError as e:
        raise HTTPException(
            status_code=422,
            detail=e.errors(include_url=False, include_context=False),
        )

    photo: bytes | None = None
    if screenshot is not None:
        data = await _read_screenshot(screenshot)
        if data:
            if not _is_supported_image(data):
                raise HTTPException(
                    status_code=400, detail="Screenshot must be JPEG or PNG"
                )
            photo = data

    service = NannyService(session)
    try:
        db_event, duplicate = await service.record_event(device, payload)
    except NannyError as e:
        raise HTTPException(status_code=409, detail=str(e))

    # Повтор уже доставленного события не отправляем. Если прошлая попытка не
    # удалась (notified=False) — повторяем, в т.ч. с новым скриншотом.
    if db_event.notify and not db_event.notified:
        device_name = device.name
        owner_chat_id = device.owner_user_id
        job = DeliveryJob(
            chat_id=owner_chat_id,
            text=format_event_caption(device_name, db_event),
            photo=photo,
            event_id=db_event.id,
        )
        try:
            future = notifier.submit(job)
        except RuntimeError:
            future = None
            logger.warning("Нотификатор остановлен, событие %s не отправлено", db_event.id)

        if future is not None:
            try:
                await asyncio.wait_for(asyncio.shield(future), timeout=NOTIFY_WAIT_SECONDS)
            except asyncio.TimeoutError:
                logger.warning(
                    "Доставка события %s в Telegram не уложилась в %s с",
                    db_event.id,
                    NOTIFY_WAIT_SECONDS,
                )
        # воркер обновляет флаги доставки в БД сам — перечитываем актуальное
        await session.rollback()
        await session.refresh(db_event)

    return {
        "status": "ok",
        "event_id": db_event.id,
        "duplicate": duplicate,
        "notified": bool(db_event.notified),
        "photo_sent": bool(db_event.photo_sent),
    }
