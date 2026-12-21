"""
Дневной дайджест StrictNanny: каждый вечер в 21:00 (МСК) родителю приходит
сводка по событиям за день из SQLite (скриншотов на сервере нет).
"""
from __future__ import annotations

import logging
from datetime import datetime, time, timedelta

from aiogram import Bot

from database.database import async_session_factory
from handlers.nanny_views import build_daily_digest_text, is_device_paused
from services.nanny_service import NannyService
from utils.time_utils import now_msk

logger = logging.getLogger(__name__)

DIGEST_EVENTS_LIMIT = 2000


async def build_digests(
    now: datetime | None = None,
    session_factory=async_session_factory,
) -> list[tuple[int, str]]:
    """Возвращает список (chat_id родителя, текст дайджеста) по устройствам."""
    now = now or now_msk()
    day_start = datetime.combine(now.date(), time.min)
    day_end = day_start + timedelta(days=1)

    digests: list[tuple[int, str]] = []
    async with session_factory() as session:
        service = NannyService(session)
        devices = await service.repo.list_all_devices()
        for device in devices:
            if is_device_paused(device, now):
                continue
            events, _total = await service.list_events(
                device.id,
                date_from=day_start,
                date_to=day_end,
                limit=DIGEST_EVENTS_LIMIT,
                offset=0,
            )
            text = build_daily_digest_text(device, events, day_start, now)
            digests.append((device.owner_user_id, text))
    return digests


class NannyDigestScheduler:
    """Задача APScheduler: рассылка дневных дайджестов."""

    @staticmethod
    async def run_daily_digest(
        bot: Bot,
        now: datetime | None = None,
        session_factory=async_session_factory,
    ) -> int:
        try:
            digests = await build_digests(now=now, session_factory=session_factory)
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось подготовить дайджесты StrictNanny")
            return 0

        sent = 0
        for chat_id, text in digests:
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                sent += 1
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Не удалось отправить дайджест StrictNanny в чат %s", chat_id
                )
        logger.info("Дайджест StrictNanny отправлен: %s сообщ.", sent)
        return sent
