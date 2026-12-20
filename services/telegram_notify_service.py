import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties

from bot.config import config

logger = logging.getLogger(__name__)


async def send_message_to_user(chat_id: int, text: str) -> None:
    """
    Отправляет сообщение пользователю Telegram от имени бота.
    Используется WebApp-процессом для уведомлений.
    """
    bot = Bot(
        token=config.token,
        default=DefaultBotProperties(parse_mode="HTML"),
    )
    try:
        await bot.send_message(chat_id=chat_id, text=text)
    finally:
        await bot.session.close()


async def send_location_to_user(
    chat_id: int, latitude: float, longitude: float
) -> None:
    """Отправляет геопозицию пользователю Telegram от имени бота."""
    bot = Bot(
        token=config.token,
        default=DefaultBotProperties(parse_mode="HTML"),
    )
    try:
        await bot.send_location(
            chat_id=chat_id, latitude=latitude, longitude=longitude
        )
    finally:
        await bot.session.close()
