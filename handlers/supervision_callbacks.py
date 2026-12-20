import html
import logging

from aiogram import Router, types
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import User
from services.supervision_service import (
    SupervisionService,
    build_back_online_text,
)

logger = logging.getLogger(__name__)
router = Router()


@router.callback_query(
    lambda c: c.data and c.data.startswith("supervision_ok:")
)
async def confirm_supervision_check(
    callback: types.CallbackQuery,
    session: AsyncSession,
    db_user: User,
):
    """Подтверждение проверки «Всё в порядке»."""
    try:
        check_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("❌ Неверный формат данных", show_alert=True)
        return

    service = SupervisionService(session)
    result = await service.confirm_check(check_id, db_user.id)

    if not result.get("ok"):
        await callback.answer(result.get("error", "Ошибка"), show_alert=True)
        return

    await callback.answer("✅ Отмечено")

    if callback.message and callback.message.text:
        try:
            base_text = html.escape(callback.message.text)
            await callback.message.edit_text(
                text=(
                    f"{base_text}\n\n"
                    "✅ <b>Вы подтвердили, что всё в порядке.</b>"
                ),
                parse_mode="HTML",
                reply_markup=None,
            )
        except Exception:
            logger.exception("Не удалось обновить сообщение проверки")

    if result["missed_before"] > 0:
        try:
            await callback.bot.send_message(
                chat_id=result["supervisor_id"],
                text=build_back_online_text(
                    result["requester_name"], result["missed_before"]
                ),
                parse_mode="HTML",
            )
        except Exception:
            logger.exception(
                "Не удалось уведомить присматривающего %s",
                result["supervisor_id"],
            )
