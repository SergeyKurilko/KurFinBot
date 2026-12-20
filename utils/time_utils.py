from datetime import datetime
from zoneinfo import ZoneInfo

MOSCOW_TZ = ZoneInfo("Europe/Moscow")


def now_msk() -> datetime:
    """Текущее время по Москве без tzinfo (единый формат для SQLite DateTime)."""
    return datetime.now(MOSCOW_TZ).replace(tzinfo=None)
