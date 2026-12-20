import html
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Supervision, SupervisionCheck, User
from repository.supervision_repo import SupervisionRepository
from repository.user_repo import UserRepository
from utils.time_utils import now_msk

MAX_MISSED_CHECKS = 3
MIN_INTERVAL_MINUTES = 1
MAX_INTERVAL_MINUTES = 1440
MAX_REASON_LENGTH = 500


def escape_text(value: str) -> str:
    return html.escape(value or "", quote=False)


def display_name(user: User | None, fallback_id: int | None = None) -> str:
    if user is not None:
        return escape_text(user.username or str(user.id))
    return escape_text(str(fallback_id or ""))


def interval_label(minutes: int) -> str:
    return f"{minutes} мин."


def build_start_supervisor_text(
    requester_name: str,
    reason: str,
    interval_minutes: int,
    has_location: bool,
) -> str:
    location_line = (
        "📍 Геопозиция пользователя отправлена следующим сообщением."
        if has_location
        else "📍 Геопозиция недоступна (пользователь не дал доступ)."
    )
    return (
        "🆘 <b>Вас выбрали присматривающим</b>\n\n"
        f"Пользователь: <b>{requester_name}</b>\n"
        f"Причина: {escape_text(reason)}\n"
        f"Интервал проверки: каждые <b>{interval_label(interval_minutes)}</b>\n\n"
        "Я буду присылать вам алерт, если пользователь не ответит на проверку.\n"
        f"{location_line}"
    )


def build_check_text(interval_minutes: int) -> str:
    return (
        "🟢 <b>Проверка: всё в порядке?</b>\n\n"
        "Пожалуйста, подтвердите, что с вами всё хорошо.\n"
        f"Ответьте до следующей проверки (через {interval_label(interval_minutes)})."
    )


def build_check_keyboard(check_id: int):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Всё в порядке",
                    callback_data=f"supervision_ok:{check_id}",
                )
            ]
        ]
    )


def build_alert_text(
    requester_name: str,
    reason: str,
    missed_checks: int,
    sent_at: datetime,
    stopped: bool,
) -> str:
    text = (
        "⚠️ <b>Пользователь не отвечает на проверку!</b>\n\n"
        f"Пользователь: <b>{requester_name}</b>\n"
        f"Причина присмотра: {escape_text(reason)}\n"
        f"Пропущено проверок подряд: <b>{missed_checks}/{MAX_MISSED_CHECKS}</b>\n"
        f"Последняя проверка отправлена: {sent_at.strftime('%d.%m.%Y %H:%M')}\n\n"
    )
    if stopped:
        text += (
            "🛑 Пользователь пропустил 3 проверки подряд — "
            "присмотр автоматически остановлен."
        )
    else:
        text += "Пожалуйста, свяжитесь с пользователем."
    return text


def build_back_online_text(requester_name: str, missed_checks: int) -> str:
    return (
        "✅ <b>Пользователь снова на связи</b>\n\n"
        f"<b>{requester_name}</b> ответил(а) на проверку после пропуска "
        f"(пропущено проверок: {missed_checks})."
    )


def build_stop_supervisor_text(requester_name: str) -> str:
    return (
        "Пользователь, за которым вы присматривали, "
        f"<b>{requester_name}</b> выключил присмотр."
    )


def build_auto_stopped_requester_text() -> str:
    return (
        "⚠️ <b>Присмотр остановлен</b>\n\n"
        "Вы пропустили 3 проверки подряд, поэтому присмотр автоматически завершён."
    )


def serialize_supervision(supervision: Supervision) -> dict:
    supervisor_name = None
    if supervision.supervisor is not None:
        supervisor_name = supervision.supervisor.username or str(
            supervision.supervisor.id
        )
    return {
        "id": supervision.id,
        "supervisor_id": supervision.supervisor_id,
        "supervisor_username": supervisor_name,
        "reason": supervision.reason,
        "interval_minutes": supervision.interval_minutes,
        "status": supervision.status,
        "created_at": supervision.created_at.isoformat()
        if supervision.created_at
        else None,
        "next_check_at": supervision.next_check_at.isoformat()
        if supervision.next_check_at
        else None,
        "missed_checks": supervision.missed_checks,
        "has_location": supervision.last_latitude is not None
        and supervision.last_longitude is not None,
    }


def _alert_payload(supervision: Supervision, check: SupervisionCheck, stopped: bool) -> dict:
    return {
        "check_id": check.id,
        "supervision_id": supervision.id,
        "requester_id": supervision.requester_id,
        "supervisor_id": supervision.supervisor_id,
        "requester_name": display_name(
            supervision.requester, supervision.requester_id
        ),
        "reason": supervision.reason,
        "missed_checks": supervision.missed_checks,
        "sent_at": check.sent_at,
        "stopped": stopped,
        "latitude": supervision.last_latitude,
        "longitude": supervision.last_longitude,
    }


class SupervisionService:
    """Бизнес-логика присмотра и периодических проверок."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = SupervisionRepository(session)
        self.user_repo = UserRepository(session)

    async def list_supervisors(self, requester_id: int) -> list[User]:
        return await self.user_repo.get_all_except(requester_id)

    async def get_current(self, requester_id: int) -> Optional[Supervision]:
        return await self.repo.get_active_by_requester(requester_id)

    async def start_supervision(
        self,
        requester_id: int,
        supervisor_id: int,
        reason: str,
        interval_minutes: int,
        latitude: Optional[float],
        longitude: Optional[float],
    ) -> Supervision:
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("Укажите причину присмотра")
        if len(reason) > MAX_REASON_LENGTH:
            raise ValueError(f"Причина не должна превышать {MAX_REASON_LENGTH} символов")
        if not (
            MIN_INTERVAL_MINUTES <= interval_minutes <= MAX_INTERVAL_MINUTES
        ):
            raise ValueError(
                f"Интервал должен быть от {MIN_INTERVAL_MINUTES} "
                f"до {MAX_INTERVAL_MINUTES} минут"
            )
        if supervisor_id == requester_id:
            raise ValueError("Нельзя выбрать присматривающим самого себя")
        if (latitude is None) != (longitude is None):
            raise ValueError("Укажите широту и долготу вместе")

        supervisor = await self.user_repo.get_by_telegram_id(supervisor_id)
        if not supervisor:
            raise ValueError("Выбранный пользователь не найден")

        active = await self.repo.get_active_by_requester(requester_id)
        if active:
            raise ValueError("У вас уже есть активный присмотр")

        now = now_msk()
        supervision = await self.repo.create_supervision(
            requester_id=requester_id,
            supervisor_id=supervisor_id,
            reason=reason,
            interval_minutes=interval_minutes,
            created_at=now,
            next_check_at=now + timedelta(minutes=interval_minutes),
            latitude=latitude,
            longitude=longitude,
            location_at=now if latitude is not None else None,
        )
        await self.session.flush()
        return supervision

    async def stop_supervision(self, requester_id: int) -> Optional[Supervision]:
        supervision = await self.repo.get_active_by_requester(requester_id)
        if not supervision:
            return None
        supervision.status = "stopped"
        supervision.stopped_at = now_msk()
        supervision.next_check_at = None
        await self.repo.cancel_pending_checks(supervision.id)
        await self.session.commit()
        return supervision

    async def expire_overdue_checks(self, now: datetime) -> list[dict]:
        checks = await self.repo.get_due_pending_checks(now)
        alerts: list[dict] = []
        for check in checks:
            supervision = check.supervision
            if supervision is None or supervision.status != "active":
                check.status = "cancelled"
                continue
            check.status = "missed"
            check.alert_sent_at = now
            supervision.missed_checks += 1
            stopped = supervision.missed_checks >= MAX_MISSED_CHECKS
            if stopped:
                supervision.status = "stopped"
                supervision.stopped_at = now
                supervision.next_check_at = None
            alerts.append(_alert_payload(supervision, check, stopped))
        if checks:
            await self.session.commit()
        return alerts

    async def prepare_due_checks(self, now: datetime) -> list[dict]:
        supervisions = await self.repo.get_active_due(now)
        prepared: list[dict] = []
        for supervision in supervisions:
            pending = await self.repo.get_pending_check(supervision.id)
            if pending:
                continue
            interval = supervision.interval_minutes
            check = await self.repo.create_check(
                supervision_id=supervision.id,
                sent_at=now,
                deadline_at=now + timedelta(minutes=interval),
            )
            supervision.next_check_at = now + timedelta(minutes=interval)
            prepared.append(
                {
                    "check_id": check.id,
                    "supervision_id": supervision.id,
                    "requester_id": supervision.requester_id,
                    "supervisor_id": supervision.supervisor_id,
                    "interval_minutes": interval,
                }
            )
        if prepared:
            await self.session.commit()
        return prepared

    async def mark_check_sent(self, check_id: int, message_id: int) -> None:
        check = await self.repo.get_check_with_supervision(check_id)
        if check and check.status == "pending":
            check.telegram_message_id = message_id
            await self.session.commit()

    async def mark_check_delivery_failed(
        self, check_id: int, now: datetime
    ) -> Optional[dict]:
        check = await self.repo.get_check_with_supervision(check_id)
        if not check or check.status != "pending":
            return None
        supervision = check.supervision
        if supervision is None or supervision.status != "active":
            check.status = "cancelled"
            await self.session.commit()
            return None
        check.status = "missed"
        check.alert_sent_at = now
        supervision.missed_checks += 1
        stopped = supervision.missed_checks >= MAX_MISSED_CHECKS
        if stopped:
            supervision.status = "stopped"
            supervision.stopped_at = now
            supervision.next_check_at = None
        await self.session.commit()
        return _alert_payload(supervision, check, stopped)

    async def confirm_check(self, check_id: int, user_id: int) -> dict:
        check = await self.repo.get_check_with_supervision(check_id)
        if not check:
            return {"ok": False, "error": "Проверка не найдена"}

        supervision = check.supervision
        if supervision is None:
            return {"ok": False, "error": "Присмотр не найден"}
        if supervision.requester_id != user_id:
            return {"ok": False, "error": "Это не ваша проверка"}
        if supervision.status != "active":
            return {"ok": False, "error": "Присмотр уже завершён"}
        if check.status == "confirmed":
            return {"ok": False, "error": "Вы уже подтвердили эту проверку"}
        if check.status != "pending":
            return {"ok": False, "error": "Время ответа на проверку истекло"}

        now = now_msk()
        if now >= check.deadline_at:
            return {"ok": False, "error": "Время ответа на проверку истекло"}

        missed_before = supervision.missed_checks
        check.status = "confirmed"
        check.answered_at = now
        supervision.missed_checks = 0
        await self.session.commit()

        return {
            "ok": True,
            "check_id": check.id,
            "supervision_id": supervision.id,
            "supervisor_id": supervision.supervisor_id,
            "requester_name": display_name(
                supervision.requester, supervision.requester_id
            ),
            "missed_before": missed_before,
            "message_id": check.telegram_message_id,
            "chat_id": supervision.requester_id,
        }
