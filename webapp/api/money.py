# webapp/api/money.py
from fastapi import APIRouter, Depends, HTTPException, Header
from sqlalchemy.ext.asyncio import AsyncSession

from webapp.api.auth import verify_telegram_init_data
from webapp.dependencies import get_db_session
from services.user_service import UserService
from services.money_service import MoneyService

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
