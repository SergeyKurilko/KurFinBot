# webapp/api/money.py
import html
import logging

from fastapi import APIRouter, Depends, HTTPException, Header
from sqlalchemy.ext.asyncio import AsyncSession

from webapp.api.auth import verify_telegram_init_data
from webapp.dependencies import get_db_session
from webapp.models import PayoutRequest
from services.user_service import UserService
from services.money_service import MoneyService
from services.telegram_notify_service import send_message_to_user

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/me")
async def get_my_money_profile(
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """
    Получить бонусный профиль текущего пользователя:
    имя, score, баланс и размер ежедневного бонуса.
    """
    try:
        # Проверяем данные Telegram
        telegram_user = verify_telegram_init_data(init_data)

        # Получаем пользователя из БД
        user_service = UserService(db_session)
        user = await user_service.get_user(telegram_user["id"])

        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # Получаем финансовую информацию пользователя
        money_service = MoneyService(db_session)
        money = await money_service.get_money_info_by_user_id(user.id)

        if not money:
            raise HTTPException(status_code=404, detail="Money info not found")

        return {
            "status": "ok",
            "profile": {
                "username": user.username,
                "scores": money.scores,
                "balance": money.balance,
                "daily_reward": money.daily_reward,
            },
        }

    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/bosses")
async def get_bosses(
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Список боссов, которым получатель может отправить запрос на выплату"""
    try:
        telegram_user = verify_telegram_init_data(init_data)

        user_service = UserService(db_session)
        user = await user_service.get_user(telegram_user["id"])

        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        if user.is_boss:
            raise HTTPException(
                status_code=403, detail="Access denied. Only for employees"
            )

        bosses = await user_service.get_all_bosses()

        return {
            "status": "ok",
            "bosses": [
                {"id": boss.id, "username": boss.username} for boss in bosses
            ],
        }

    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/payout-requests")
async def create_payout_request(
    request: PayoutRequest,
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """
    Запрос получателя на выплату.
    Бот отправляет выбранному боссу сообщение в Telegram.
    """
    try:
        telegram_user = verify_telegram_init_data(init_data)

        user_service = UserService(db_session)
        user = await user_service.get_user(telegram_user["id"])

        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        if user.is_boss:
            raise HTTPException(
                status_code=403, detail="Access denied. Only for employees"
            )

        money_service = MoneyService(db_session)
        money = await money_service.get_money_info_by_user_id(user.id)

        if not money:
            raise HTTPException(status_code=404, detail="Money info not found")

        if money.balance <= 0:
            raise HTTPException(
                status_code=400,
                detail="Запрос выплаты доступен только при положительном балансе",
            )

        boss = await user_service.get_user(request.boss_id)

        if not boss or not boss.is_boss:
            raise HTTPException(status_code=404, detail="Boss not found")

        if request.full:
            amount = money.balance
            action_text = "списать все бонусы"
        else:
            amount = request.amount

            if amount > money.balance:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Сумма не может быть больше баланса. "
                        f"Текущий баланс: {money.balance} руб."
                    ),
                )

            action_text = f"списать сумму: {amount} руб."

        username = html.escape(user.username or str(user.id))
        message_text = (
            "💸 <b>Запрос на выплату</b>\n\n"
            f"Получатель: <b>{username}</b>\n"
            f"Просит: {action_text}\n"
            f"Текущий баланс: {money.balance} руб."
        )

        try:
            await send_message_to_user(boss.id, message_text)
        except Exception:
            logger.exception(
                "Не удалось отправить запрос на выплату боссу %s", boss.id
            )
            raise HTTPException(
                status_code=502,
                detail="Не удалось отправить запрос боссу. Попробуйте позже.",
            )

        return {
            "status": "ok",
            "message": "Запрос отправлен",
            "full": request.full,
            "amount": amount,
        }

    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
