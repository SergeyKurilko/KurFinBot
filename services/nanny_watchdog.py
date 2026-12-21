"""
Фоновый watchdog StrictNanny: если агент молчит дольше 5 минут в активном режиме
наблюдения — шлём родителю алерт в Telegram (и повторяем не чаще раза в 30 минут).
"""
import asyncio
import logging
from datetime import datetime

from database.database import async_session_factory
from services.nanny_notifier import (
    DeliveryJob,
    NannyNotifier,
    format_offline_alert,
)
from services.nanny_service import NannyService

logger = logging.getLogger(__name__)

WATCHDOG_INTERVAL_SECONDS = 60


async def run_watchdog_tick(
    notifier: NannyNotifier,
    now: datetime | None = None,
    session_factory=async_session_factory,
) -> int:
    """Один проход проверки; возвращает число отправленных алертов."""
    async with session_factory() as session:
        service = NannyService(session)
        alerts = await service.collect_offline_alerts(now)

    for alert in alerts:
        notifier.submit(
            DeliveryJob(
                chat_id=alert["chat_id"],
                text=format_offline_alert(
                    alert["device_name"], alert["silent_minutes"]
                ),
            )
        )
    return len(alerts)


async def nanny_watchdog_loop(
    notifier: NannyNotifier,
    interval_s: float = WATCHDOG_INTERVAL_SECONDS,
    session_factory=async_session_factory,
) -> None:
    logger.info("🐶 Nanny watchdog запущен (интервал %s с)", interval_s)
    while True:
        try:
            await run_watchdog_tick(notifier, session_factory=session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка nanny watchdog")
        await asyncio.sleep(interval_s)
