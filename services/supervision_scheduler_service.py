import logging

from aiogram import Bot

from database.database import async_session_factory
from services.supervision_service import (
    SupervisionService,
    build_alert_text,
    build_auto_stopped_requester_text,
    build_check_keyboard,
    build_check_text,
)
from utils.time_utils import now_msk

logger = logging.getLogger(__name__)


async def _send_alert(bot: Bot, alert: dict) -> None:
    text = build_alert_text(
        requester_name=alert["requester_name"],
        reason=alert["reason"],
        missed_checks=alert["missed_checks"],
        sent_at=alert["sent_at"],
        stopped=alert["stopped"],
    )
    try:
        await bot.send_message(
            chat_id=alert["supervisor_id"],
            text=text,
            parse_mode="HTML",
        )
    except Exception:
        logger.exception(
            "Не удалось отправить алерт присматривающему %s",
            alert["supervisor_id"],
        )

    if alert["latitude"] is not None and alert["longitude"] is not None:
        try:
            await bot.send_location(
                chat_id=alert["supervisor_id"],
                latitude=alert["latitude"],
                longitude=alert["longitude"],
            )
        except Exception:
            logger.exception(
                "Не удалось отправить геопозицию присматривающему %s",
                alert["supervisor_id"],
            )

    if alert["stopped"]:
        try:
            await bot.send_message(
                chat_id=alert["requester_id"],
                text=build_auto_stopped_requester_text(),
                parse_mode="HTML",
            )
        except Exception:
            logger.exception(
                "Не удалось сообщить пользователю %s об остановке присмотра",
                alert["requester_id"],
            )


async def _send_check(bot: Bot, task: dict) -> None:
    check_id = task["check_id"]
    try:
        message = await bot.send_message(
            chat_id=task["requester_id"],
            text=build_check_text(task["interval_minutes"]),
            parse_mode="HTML",
            reply_markup=build_check_keyboard(check_id),
        )
    except Exception:
        logger.exception(
            "Не удалось отправить проверку пользователю %s",
            task["requester_id"],
        )
        async with async_session_factory() as session:
            service = SupervisionService(session)
            alert = await service.mark_check_delivery_failed(check_id, now_msk())
        if alert:
            await _send_alert(bot, alert)
        return

    async with async_session_factory() as session:
        service = SupervisionService(session)
        await service.mark_check_sent(check_id, message.message_id)


class SupervisionScheduler:
    """Периодическая обработка активных присмотров."""

    @staticmethod
    async def run_tick(bot: Bot) -> None:
        now = now_msk()

        # 1. Просроченные проверки: алерт присматривающему / авто-стоп после 3 пропусков
        async with async_session_factory() as session:
            service = SupervisionService(session)
            alerts = await service.expire_overdue_checks(now)

        for alert in alerts:
            await _send_alert(bot, alert)

        # 2. Новые проверки для активных сессий
        async with async_session_factory() as session:
            service = SupervisionService(session)
            tasks = await service.prepare_due_checks(now)

        for task in tasks:
            await _send_check(bot, task)
