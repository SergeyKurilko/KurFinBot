from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.jobstores.base import JobLookupError
import logging

from aiogram import Bot

from services.scheduler_service import DailyRewardScheduler
from services.supervision_scheduler_service import SupervisionScheduler
from services.nanny_digest_service import NannyDigestScheduler
from utils.time_utils import MOSCOW_TZ

logger = logging.getLogger(__name__)

# Глобальный экземпляр планировщика
scheduler = AsyncIOScheduler(timezone=MOSCOW_TZ)

SUPERVISION_TICK_SECONDS = 15


def setup_scheduler(bot: Bot):
    """Настройка планировщика задач"""

    # Очищаем существующие задачи (если есть)
    for job_id in (
        "daily_reward_morning",
        "daily_reward_evening",
        "supervision_tick",
        "nanny_daily_digest",
    ):
        try:
            scheduler.remove_job(job_id)
        except JobLookupError:
            pass

    # Проверка начислений на утро
    scheduler.add_job(
        DailyRewardScheduler.run_daily_rewards_job,
        trigger=CronTrigger(hour=6, minute=0, timezone=MOSCOW_TZ),
        id="daily_reward_morning",
        name="Ежедневное начисление наград (утро)",
        replace_existing=True,
    )

    # Проверка начислений на вечер
    scheduler.add_job(
        DailyRewardScheduler.run_daily_rewards_job,
        trigger=CronTrigger(hour=19, minute=0, timezone=MOSCOW_TZ),
        id="daily_reward_evening",
        name="Ежедневное начисление наград (вечер)",
        replace_existing=True,
    )

    # Проверки присмотра
    scheduler.add_job(
        SupervisionScheduler.run_tick,
        trigger=IntervalTrigger(seconds=SUPERVISION_TICK_SECONDS),
        args=[bot],
        id="supervision_tick",
        name="Проверки присмотра",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    # Дневной дайджест StrictNanny (учёба учащегося)
    scheduler.add_job(
        NannyDigestScheduler.run_daily_digest,
        trigger=CronTrigger(hour=21, minute=0, timezone=MOSCOW_TZ),
        args=[bot],
        id="nanny_daily_digest",
        name="Дневной дайджест StrictNanny",
        replace_existing=True,
    )

    logger.info(
        "⏰ Планировщик настроен: 6:00, 19:00, 21:00 (StrictNanny) и проверки присмотра каждые %s сек.",
        SUPERVISION_TICK_SECONDS,
    )


async def start_scheduler(bot: Bot):
    """Запуск планировщика"""
    setup_scheduler(bot)
    scheduler.start()
    logger.info("✅ Планировщик задач запущен")


async def stop_scheduler():
    """Остановка планировщика"""
    scheduler.shutdown(wait=True)
    logger.info("🛑 Планировщик задач остановлен")
