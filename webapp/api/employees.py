# webapp/api/employees.py
from fastapi import APIRouter, Depends, HTTPException, Header
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Money, User
from webapp.api.auth import verify_telegram_init_data
from webapp.dependencies import get_db_session
from webapp.models import (
    DailyRewardRequest,
    PartialPayoutRequest,
    ScoreChangeRequest,
)
from services.user_service import UserService
from services.money_service import MoneyService

router = APIRouter()


def build_employee_payload(employee: User, money: Money) -> dict:
    """Данные получателя для Mini App"""
    return {
        "id": employee.id,
        "username": employee.username,
        "scores": money.scores,
        "balance": money.balance,
        "daily_reward": money.daily_reward,
    }


async def get_boss(
    init_data: str,
    db_session: AsyncSession,
) -> User:
    """Проверяет, что запрос пришёл от босса"""
    try:
        telegram_user = verify_telegram_init_data(init_data)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))

    user_service = UserService(db_session)
    user = await user_service.get_user(telegram_user["id"])

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if not user.is_boss:
        raise HTTPException(
            status_code=403, detail="Access denied. Only for bosses"
        )

    return user


async def get_employee_with_money(
    employee_id: int,
    db_session: AsyncSession,
) -> tuple[User, Money]:
    """Получает получателя и его бонусную запись"""
    user_service = UserService(db_session)
    employee = await user_service.get_user(employee_id)

    if not employee or employee.is_boss:
        raise HTTPException(status_code=404, detail="Employee not found")

    money_service = MoneyService(db_session)
    money = await money_service.get_money_info_by_user_id(employee_id)

    if not money:
        raise HTTPException(status_code=404, detail="Money info not found")

    return employee, money


@router.get("")
async def get_employees(
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Список всех получателей с их бонусными данными"""
    try:
        await get_boss(init_data, db_session)

        user_service = UserService(db_session)
        employees = await user_service.get_all_employees()

        money_service = MoneyService(db_session)
        money_by_user_id = {
            money.user_id: money for money in await money_service.get_all_money_info()
        }

        result = []
        for employee in employees:
            money = money_by_user_id.get(employee.id)
            if money:
                result.append(build_employee_payload(employee, money))

        return {"status": "ok", "employees": result}

    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{employee_id}")
async def get_employee(
    employee_id: int,
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Профиль получателя"""
    try:
        await get_boss(init_data, db_session)
        employee, money = await get_employee_with_money(employee_id, db_session)

        return {
            "status": "ok",
            "employee": build_employee_payload(employee, money),
        }

    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{employee_id}/scores/add")
async def add_scores(
    employee_id: int,
    request: ScoreChangeRequest,
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Начислить score получателю"""
    try:
        await get_boss(init_data, db_session)
        employee, money = await get_employee_with_money(employee_id, db_session)

        money_service = MoneyService(db_session)
        updated_money = await money_service.add_score_by_money_id(
            money_id=money.id, scores=request.scores
        )

        if not updated_money:
            raise HTTPException(status_code=400, detail="Failed to add scores")

        return {
            "status": "ok",
            "employee": build_employee_payload(employee, updated_money),
        }

    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{employee_id}/scores/remove")
async def remove_scores(
    employee_id: int,
    request: ScoreChangeRequest,
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Списать score у получателя"""
    try:
        await get_boss(init_data, db_session)
        employee, money = await get_employee_with_money(employee_id, db_session)

        money_service = MoneyService(db_session)
        updated_money = await money_service.reduce_score_by_money_id(
            money_id=money.id, scores=request.scores
        )

        if not updated_money:
            raise HTTPException(status_code=400, detail="Failed to remove scores")

        return {
            "status": "ok",
            "employee": build_employee_payload(employee, updated_money),
        }

    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.patch("/{employee_id}/daily-reward")
async def update_daily_reward(
    employee_id: int,
    request: DailyRewardRequest,
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Изменить ежедневный бонус получателя"""
    try:
        await get_boss(init_data, db_session)
        employee, money = await get_employee_with_money(employee_id, db_session)

        money_service = MoneyService(db_session)
        updated_money = await money_service.update_daily_reward(
            money_id=money.id, new_reward=request.daily_reward
        )

        if not updated_money:
            raise HTTPException(status_code=400, detail="Failed to update daily reward")

        return {
            "status": "ok",
            "employee": build_employee_payload(employee, updated_money),
        }

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{employee_id}/payout")
async def pay_out(
    employee_id: int,
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Полная выплата: сбрасывает score и баланс в 0"""
    try:
        await get_boss(init_data, db_session)
        employee, money = await get_employee_with_money(employee_id, db_session)

        if money.balance <= 0:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Выплата недоступна при нулевом или отрицательном балансе. "
                    f"Текущий баланс: {money.balance} руб."
                ),
            )

        paid_balance = money.balance
        paid_scores = money.scores

        money_service = MoneyService(db_session)
        updated_money = await money_service.pay_out(money.id)

        return {
            "status": "ok",
            "paid_balance": paid_balance,
            "paid_scores": paid_scores,
            "employee": build_employee_payload(employee, updated_money),
        }

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{employee_id}/payout/partial")
async def pay_out_partial(
    employee_id: int,
    request: PartialPayoutRequest,
    init_data: str = Header(..., alias="X-Telegram-Init-Data"),
    db_session: AsyncSession = Depends(get_db_session),
):
    """Частичная выплата: уменьшает баланс на указанную сумму"""
    try:
        await get_boss(init_data, db_session)
        employee, money = await get_employee_with_money(employee_id, db_session)

        if request.amount > money.balance:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Сумма выплаты не может быть больше баланса. "
                    f"Текущий баланс: {money.balance} руб."
                ),
            )

        money_service = MoneyService(db_session)
        updated_money = await money_service.pay_out_partial(
            money.id, request.amount
        )

        if not updated_money:
            raise HTTPException(status_code=400, detail="Failed to pay out")

        return {
            "status": "ok",
            "paid_amount": request.amount,
            "employee": build_employee_payload(employee, updated_money),
        }

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
