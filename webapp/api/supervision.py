import logging

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import User
from services.supervision_service import (
    SupervisionService,
    build_start_supervisor_text,
    build_stop_supervisor_text,
    display_name,
    serialize_supervision,
)
from services.telegram_notify_service import (
    send_location_to_user,
    send_message_to_user,
)
from services.user_service import UserService
from webapp.api.auth import verify_telegram_init_data
from webapp.dependencies import get_db_session
from webapp.models import StartSupervisionRequest

logger = logging.getLogger(__name__)

router = APIRouter()


async def _get_current_user(init_data: str, db_session: AsyncSession) -> User:
    try:
        telegram_user = verify_telegram_init_data(init_data)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))

    user_service = UserService(db_session)
    user = await user_service.get_user(telegram_user["id"])
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@router.get("/supervisors")
async def get_supervisors(
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Список пользователей, которых можно выбрать присматривающим."""
    try:
        user = await _get_current_user(init_data, db_session)
        service = SupervisionService(db_session)
        supervisors = await service.list_supervisors(user.id)
        return {
            "status": "ok",
            "supervisors": [
                {"id": item.id, "username": item.username}
                for item in supervisors
            ],
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Ошибка получения списка присматривающих")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/current")
async def get_current_supervision(
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Текущая активная сессия присмотра пользователя."""
    try:
        user = await _get_current_user(init_data, db_session)
        service = SupervisionService(db_session)
        supervision = await service.get_current(user.id)
        return {
            "status": "ok",
            "active": supervision is not None,
            "supervision": serialize_supervision(supervision)
            if supervision
            else None,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Ошибка получения текущего присмотра")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/start")
async def start_supervision(
    request: StartSupervisionRequest,
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Начать присмотр: уведомить присматривающего и передать геопозицию."""
    try:
        user = await _get_current_user(init_data, db_session)
        service = SupervisionService(db_session)
        try:
            supervision = await service.start_supervision(
                requester_id=user.id,
                supervisor_id=request.supervisor_id,
                reason=request.reason,
                interval_minutes=request.interval_minutes,
                latitude=request.latitude,
                longitude=request.longitude,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        has_location = (
            request.latitude is not None and request.longitude is not None
        )
        text = build_start_supervisor_text(
            requester_name=display_name(user),
            reason=request.reason,
            interval_minutes=request.interval_minutes,
            has_location=has_location,
        )
        try:
            await send_message_to_user(supervision.supervisor_id, text)
        except Exception:
            logger.exception(
                "Не удалось уведомить присматривающего %s",
                supervision.supervisor_id,
            )
            await db_session.rollback()
            raise HTTPException(
                status_code=502,
                detail=(
                    "Не удалось отправить уведомление выбранному пользователю. "
                    "Попробуйте позже."
                ),
            )

        if has_location:
            try:
                await send_location_to_user(
                    supervision.supervisor_id,
                    request.latitude,
                    request.longitude,
                )
            except Exception:
                logger.exception(
                    "Не удалось отправить геопозицию присматривающему %s",
                    supervision.supervisor_id,
                )

        await db_session.commit()
        current = await service.get_current(user.id)
        return {
            "status": "ok",
            "message": "Присмотр начат",
            "supervision": serialize_supervision(current),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Ошибка запуска присмотра")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/stop")
async def stop_supervision(
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Завершить текущий присмотр и уведомить присматривающего."""
    try:
        user = await _get_current_user(init_data, db_session)
        service = SupervisionService(db_session)
        supervision = await service.stop_supervision(user.id)
        if not supervision:
            raise HTTPException(
                status_code=404, detail="Активный присмотр не найден"
            )

        text = build_stop_supervisor_text(display_name(user))
        try:
            await send_message_to_user(supervision.supervisor_id, text)
        except Exception:
            logger.exception(
                "Не удалось уведомить присматривающего %s об остановке",
                supervision.supervisor_id,
            )

        return {
            "status": "ok",
            "message": "Присмотр завершён",
            "supervision": serialize_supervision(supervision),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Ошибка остановки присмотра")
        raise HTTPException(status_code=500, detail=str(e))
