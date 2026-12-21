"""
Telegram-интерфейс родителя для StrictNanny (M2): меню «🎓 Учёба».

Все действия доступны только боссу (`db_user.is_boss`). Устройства и правила
проверяются на принадлежность текущему родителю.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, time, timedelta
from typing import Any

from aiogram import Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import config
from database.models import User
from database.nanny_models import NannyDevice, NannyRule
from handlers import nanny_views as views
from handlers.states import NannyStates
from keyboards import nanny_keyboards as kb
from services.nanny_pairing import encode_pairing_key, normalize_server_url
from services.nanny_service import (
    COMMAND_RESTART_AGENT,
    COMMAND_SCREENSHOT_NOW,
    NannyNotFoundError,
    NannyService,
)
from utils.time_utils import now_msk
from webapp.api.nanny_schemas import RuleIn

logger = logging.getLogger(__name__)

router = Router()


# ---------- Вспомогательные ----------


def _is_boss(db_user: User) -> bool:
    return bool(getattr(db_user, "is_boss", False))


async def _answer(
    callback: types.CallbackQuery, text: str | None = None, alert: bool = False
) -> None:
    try:
        await callback.answer(text=text, show_alert=alert)
    except Exception:  # noqa: BLE001 — callback мог устареть
        logger.debug("nanny: не удалось ответить на callback", exc_info=True)


async def _safe_edit(
    callback: types.CallbackQuery, text: str, reply_markup=None
) -> None:
    message = callback.message
    if message is None or not hasattr(message, "edit_text"):
        return
    try:
        await message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e).lower():
            logger.warning("nanny: не удалось обновить сообщение: %s", e)
    except Exception:  # noqa: BLE001
        logger.exception("nanny: ошибка редактирования сообщения")


def _parse_int(raw: str) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


async def _ensure_boss(callback: types.CallbackQuery, db_user: User) -> bool:
    if not _is_boss(db_user):
        await _answer(callback, "⛔ Только для боссов!", alert=True)
        return False
    return True


async def _owned_device(
    session: AsyncSession, db_user: User, device_id: int
) -> NannyDevice:
    return await NannyService(session).get_device_for_owner(db_user.id, device_id)


async def _owned_rule(
    service: NannyService, db_user: User, rule_id: int
) -> tuple[NannyDevice, NannyRule]:
    rule = await service.repo.get_rule(rule_id)
    if rule is None:
        raise NannyNotFoundError("Правило не найдено")
    device = await service.repo.get_device(rule.device_id)
    if device is None or device.owner_user_id != db_user.id:
        raise NannyNotFoundError("Правило не найдено")
    return device, rule


def _schedule_from_rule(rule: NannyRule) -> tuple[list[int], list[dict[str, str]]]:
    sched = views._json_loads(rule.schedule_json)
    days = [int(d) for d in sched.get("days") or [] if isinstance(d, int)]
    windows = [
        {"start": str(w["start"]), "end": str(w["end"])}
        for w in sched.get("windows") or []
        if isinstance(w, dict) and "start" in w and "end" in w
    ]
    return days, windows


async def _load_sched_state(
    state: FSMContext, device: NannyDevice, rule: NannyRule
) -> tuple[list[int], list[dict[str, str]]]:
    data = await state.get_data()
    if (
        data.get("sched_rule_id") == rule.id
        and data.get("sched_device_id") == device.id
        and "sched_days" in data
    ):
        days = [int(d) for d in data.get("sched_days") or []]
        windows = [
            {"start": str(w["start"]), "end": str(w["end"])}
            for w in data.get("sched_windows") or []
            if isinstance(w, dict)
        ]
        return days, windows
    return _schedule_from_rule(rule)


async def _save_sched_state(
    state: FSMContext,
    device: NannyDevice,
    rule: NannyRule,
    days: list[int],
    windows: list[dict[str, str]],
    fsm_state,
) -> None:
    await state.set_data(
        {
            "sched_device_id": device.id,
            "sched_rule_id": rule.id,
            "sched_days": sorted({int(d) for d in days}),
            "sched_windows": windows,
        }
    )
    await state.set_state(fsm_state)


async def _render_device(
    callback: types.CallbackQuery, device: NannyDevice
) -> None:
    now = now_msk()
    await _safe_edit(
        callback,
        views.build_device_card(device, now),
        kb.device_keyboard(device, now),
    )


async def _render_rules(
    callback: types.CallbackQuery, session: AsyncSession, device: NannyDevice
) -> None:
    rules = await NannyService(session).list_rules(device.id)
    await _safe_edit(
        callback, views.build_rules_text(device, rules), kb.rules_keyboard(device, rules)
    )


# ---------- Вход и устройства ----------


@router.callback_query(lambda c: c.data == "nanny_menu")
async def nanny_menu(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    devices = await NannyService(session).list_devices(db_user.id)
    if not devices:
        await _safe_edit(
            callback,
            views.build_no_devices_text(),
            kb.nanny_entry_keyboard([]),
        )
    elif len(devices) == 1:
        await _render_device(callback, devices[0])
    else:
        await _safe_edit(
            callback,
            views.build_devices_text(devices),
            kb.nanny_entry_keyboard(devices),
        )
    await _answer(callback)


@router.callback_query(lambda c: c.data == "nanny_devices")
async def nanny_devices(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    devices = await NannyService(session).list_devices(db_user.id)
    text = (
        views.build_devices_text(devices) if devices else views.build_no_devices_text()
    )
    await _safe_edit(callback, text, kb.nanny_entry_keyboard(devices))
    await _answer(callback)


@router.callback_query(lambda c: c.data == "nanny_pair")
async def nanny_pair(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    service = NannyService(session)
    code, expires_at = await service.create_pairing_code(db_user.id)
    devices = await service.list_devices(db_user.id)
    server_url = normalize_server_url(config.webapp_url)
    key = encode_pairing_key(code, server_url)
    await _safe_edit(
        callback,
        views.build_pairing_text(
            key, expires_at, bool(devices), server_url=server_url
        ),
        kb.pairing_keyboard(bool(devices)),
    )
    await _answer(callback)


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_device:"))
async def nanny_device_card(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    device_id = _parse_int(callback.data.split(":", 1)[1])
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)
    await _render_device(callback, device)
    await _answer(callback)


# ---------- Пауза / возобновление / снимок ----------


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_pause_menu:"))
async def nanny_pause_menu(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    device_id = _parse_int(callback.data.split(":", 1)[1])
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)
    now = now_msk()
    await _safe_edit(
        callback,
        views.build_pause_text(device, now),
        kb.pause_menu_keyboard(device, now),
    )
    await _answer(callback)


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_pause:"))
async def nanny_pause_apply(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    parts = callback.data.split(":")
    if len(parts) != 3:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    device_id = _parse_int(parts[1])
    spec = parts[2]
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)

    service = NannyService(session)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)

    if spec == "off":
        await service.pause_device(device, None)
        notice = "⏹ Наблюдение выключено до ручного включения"
    elif spec == "tomorrow":
        minutes = views.compute_pause_minutes_until_tomorrow()
        await service.pause_device(device, minutes)
        notice = "⏸ Пауза до завтра 07:00"
    else:
        minutes = _parse_int(spec)
        if minutes is None or not 1 <= minutes <= 60 * 24 * 7:
            return await _answer(callback, "❌ Неверная длительность", alert=True)
        await service.pause_device(device, minutes)
        notice = f"⏸ Пауза на {minutes} мин"

    await _render_device(callback, device)
    await _answer(callback, notice)


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_resume:"))
async def nanny_resume(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    device_id = _parse_int(callback.data.split(":", 1)[1])
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    service = NannyService(session)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)
    await service.resume_device(device)
    await _render_device(callback, device)
    await _answer(callback, "▶️ Наблюдение возобновлено")


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_screenshot:"))
async def nanny_screenshot(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    device_id = _parse_int(callback.data.split(":", 1)[1])
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    service = NannyService(session)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)
    await service.enqueue_command(device, COMMAND_SCREENSHOT_NOW)
    if service.is_online(device):
        notice = (
            "📸 Команда отправлена. Снимок придёт в этот чат через несколько секунд "
            "(на сервере не хранится)."
        )
    else:
        notice = (
            "📸 ПК сейчас не на связи. Команда в очереди — снимок придёт, как только "
            "агент выйдет на связь."
        )
    await _answer(callback, notice, alert=True)


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_restart:"))
async def nanny_restart(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    device_id = _parse_int(callback.data.split(":", 1)[1])
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    service = NannyService(session)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)
    await service.enqueue_command(device, COMMAND_RESTART_AGENT)
    await _answer(callback, "🔄 Команда перезапуска наблюдения отправлена", alert=True)


# ---------- События ----------


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_events:"))
async def nanny_events(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    parts = callback.data.split(":")
    if len(parts) != 4:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    device_id = _parse_int(parts[1])
    offset = _parse_int(parts[2])
    today_flag = _parse_int(parts[3])
    if device_id is None or offset is None or today_flag not in (0, 1):
        return await _answer(callback, "❌ Неверные данные", alert=True)
    offset = max(0, offset)
    today = today_flag == 1

    service = NannyService(session)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)

    now = now_msk()
    date_from = date_to = None
    if today:
        date_from = datetime.combine(now.date(), time.min)
        date_to = date_from + timedelta(days=1)

    page_size = views.EVENTS_PAGE_SIZE
    items, total = await service.list_events(
        device.id,
        date_from=date_from,
        date_to=date_to,
        limit=page_size,
        offset=offset,
    )
    if offset > 0 and not items and total > 0:
        offset = 0
        items, total = await service.list_events(
            device.id,
            date_from=date_from,
            date_to=date_to,
            limit=page_size,
            offset=0,
        )

    text = views.build_events_text(
        device, items, total, offset, today, page_size=page_size
    )
    await _safe_edit(
        callback,
        text,
        kb.events_keyboard(device.id, offset, today, page_size, total),
    )
    await _answer(callback)


# ---------- Правила: список и карточка ----------


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_rules:"))
async def nanny_rules(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    device_id = _parse_int(callback.data.split(":", 1)[1])
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)
    await _render_rules(callback, session, device)
    await _answer(callback)


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_rule:"))
async def nanny_rule_card(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device, rule = await _owned_rule(NannyService(session), db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    await _safe_edit(
        callback, views.build_rule_card(device, rule), kb.rule_card_keyboard(device, rule)
    )
    await _answer(callback)


@router.callback_query(
    lambda c: c.data and c.data.startswith("nanny_rule_toggle:")
)
async def nanny_rule_toggle(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    service = NannyService(session)
    try:
        device, rule = await _owned_rule(service, db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    await service.update_rule(device, rule, {"enabled": not rule.enabled})
    await _safe_edit(
        callback, views.build_rule_card(device, rule), kb.rule_card_keyboard(device, rule)
    )
    notice = "▶️ Правило включено" if rule.enabled else "⏸ Правило выключено"
    await _answer(callback, notice)


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_rule_delete:"))
async def nanny_rule_delete_ask(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        _device, rule = await _owned_rule(NannyService(session), db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    await _safe_edit(
        callback, views.build_rule_delete_confirm(rule), kb.rule_delete_keyboard(rule)
    )
    await _answer(callback)


@router.callback_query(
    lambda c: c.data and c.data.startswith("nanny_rule_delete_yes:")
)
async def nanny_rule_delete_confirm(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    service = NannyService(session)
    try:
        device, rule = await _owned_rule(service, db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    await service.delete_rule(device, rule)
    await _render_rules(callback, session, device)
    await _answer(callback, "🗑 Правило удалено")


# ---------- Мастер создания правила ----------


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_rule_new:"))
async def nanny_rule_new(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    device_id = _parse_int(callback.data.split(":", 1)[1])
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)
    await state.set_data({"rule_device_id": device.id, "rule_draft": {}})
    await state.set_state(NannyStates.nanny_rule_name)
    await _safe_edit(callback, views.rule_name_prompt(), kb.cancel_keyboard())
    await _answer(callback)


@router.message(StateFilter(NannyStates.nanny_rule_name))
async def nanny_rule_name_input(
    message: types.Message,
    state: FSMContext,
    db_user: User,
):
    if not _is_boss(db_user):
        await state.clear()
        return
    data = await state.get_data()
    if not data.get("rule_device_id"):
        await state.clear()
        await message.answer(
            "Сессия мастера устарела. Откройте «🎓 Учёба» → «Правила» заново.",
            parse_mode="HTML",
        )
        return
    name = (message.text or "").strip()
    if not name or len(name) > 100:
        await message.answer(
            "❌ Название должно быть от 1 до 100 символов.\nПопробуйте ещё раз:",
            reply_markup=kb.cancel_keyboard(),
            parse_mode="HTML",
        )
        return
    await state.update_data(rule_draft={"name": name})
    await state.set_state(NannyStates.nanny_rule_match)
    await message.answer(
        views.rule_match_prompt(name),
        reply_markup=kb.rule_templates_keyboard(),
        parse_mode="HTML",
    )


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_tpl:"))
async def nanny_rule_template(
    callback: types.CallbackQuery,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    key = callback.data.split(":", 1)[1]
    data = await state.get_data()
    draft = dict(data.get("rule_draft") or {})
    if not data.get("rule_device_id") or not draft.get("name"):
        return await _answer(
            callback,
            "Сессия мастера устарела. Нажмите «Новое правило» ещё раз.",
            alert=True,
        )

    if key in ("process", "window"):
        if key == "process":
            await state.set_state(NannyStates.nanny_rule_process)
            prompt = views.rule_process_prompt()
        else:
            await state.set_state(NannyStates.nanny_rule_window)
            prompt = views.rule_window_prompt()
        await _safe_edit(callback, prompt, kb.cancel_keyboard())
        return await _answer(callback)

    template = views.RULE_TEMPLATES.get(key)
    if template is None or template[1] is None:
        return await _answer(callback, "❌ Неизвестный шаблон", alert=True)
    # проверяем, что шаблон проходит валидацию сервера
    try:
        RuleIn(name=draft["name"], match=template[1])
    except ValidationError:
        return await _answer(callback, "❌ Ошибка шаблона правила", alert=True)

    draft["match"] = template[1]
    await state.update_data(rule_draft=draft)
    await state.set_state(NannyStates.nanny_rule_severity)
    await _safe_edit(
        callback,
        views.rule_severity_prompt(draft["name"], template[1]),
        kb.rule_severity_keyboard(),
    )
    await _answer(callback)


@router.message(StateFilter(NannyStates.nanny_rule_process))
async def nanny_rule_process_input(
    message: types.Message,
    state: FSMContext,
    db_user: User,
):
    if not _is_boss(db_user):
        await state.clear()
        return
    data = await state.get_data()
    draft = dict(data.get("rule_draft") or {})
    if not data.get("rule_device_id") or not draft.get("name"):
        await state.clear()
        await message.answer(
            "Сессия мастера устарела. Откройте «🎓 Учёба» → «Правила» заново.",
            parse_mode="HTML",
        )
        return

    raw = (message.text or "").replace("\n", ",")
    names: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        name = part.strip()
        if name and name.lower() not in seen:
            names.append(name)
            seen.add(name.lower())
    if not names or len(names) > 50 or any(len(n) > 100 for n in names):
        await message.answer(
            "❌ Нужно от 1 до 50 имён процессов (каждое до 100 символов), через запятую.\n"
            "Пример: <code>steam.exe, game.exe</code>\nПопробуйте ещё раз:",
            reply_markup=kb.cancel_keyboard(),
            parse_mode="HTML",
        )
        return

    draft["match"] = {"process": names}
    await state.update_data(rule_draft=draft)
    await state.set_state(NannyStates.nanny_rule_severity)
    await message.answer(
        views.rule_severity_prompt(draft["name"], draft["match"]),
        reply_markup=kb.rule_severity_keyboard(),
        parse_mode="HTML",
    )


@router.message(StateFilter(NannyStates.nanny_rule_window))
async def nanny_rule_window_input(
    message: types.Message,
    state: FSMContext,
    db_user: User,
):
    if not _is_boss(db_user):
        await state.clear()
        return
    data = await state.get_data()
    draft = dict(data.get("rule_draft") or {})
    if not data.get("rule_device_id") or not draft.get("name"):
        await state.clear()
        await message.answer(
            "Сессия мастера устарела. Откройте «🎓 Учёба» → «Правила» заново.",
            parse_mode="HTML",
        )
        return

    text = (message.text or "").strip()
    if not text or len(text) > 200:
        await message.answer(
            "❌ Напишите фрагмент заголовка окна длиной от 1 до 200 символов.\n"
            "Пример: <code>YouTube</code>\nПопробуйте ещё раз:",
            reply_markup=kb.cancel_keyboard(),
            parse_mode="HTML",
        )
        return

    draft["match"] = {"window_title_re": re.escape(text)}
    await state.update_data(rule_draft=draft)
    await state.set_state(NannyStates.nanny_rule_severity)
    await message.answer(
        views.rule_severity_prompt(draft["name"], draft["match"]),
        reply_markup=kb.rule_severity_keyboard(),
        parse_mode="HTML",
    )


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_sev:"))
async def nanny_rule_severity(
    callback: types.CallbackQuery,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    severity = callback.data.split(":", 1)[1]
    if severity not in views.SEVERITY_ICONS:
        return await _answer(callback, "❌ Неизвестная важность", alert=True)
    data = await state.get_data()
    draft = dict(data.get("rule_draft") or {})
    if not data.get("rule_device_id") or not draft.get("name") or not draft.get("match"):
        return await _answer(
            callback,
            "Сессия мастера устарела. Нажмите «Новое правило» ещё раз.",
            alert=True,
        )
    draft["severity"] = severity
    await state.update_data(rule_draft=draft)
    await state.set_state(NannyStates.nanny_rule_schedule)
    await _safe_edit(
        callback,
        views.rule_schedule_prompt(draft["name"], severity),
        kb.rule_schedule_presets_keyboard(),
    )
    await _answer(callback)


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_rsched:"))
async def nanny_rule_finish(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    key = callback.data.split(":", 1)[1]
    preset = views.SCHEDULE_PRESETS.get(key)
    if preset is None:
        return await _answer(callback, "❌ Неизвестное расписание", alert=True)
    data = await state.get_data()
    draft = dict(data.get("rule_draft") or {})
    device_id = _parse_int(str(data.get("rule_device_id") or ""))
    if (
        device_id is None
        or not draft.get("name")
        or not draft.get("match")
        or not draft.get("severity")
    ):
        return await _answer(
            callback,
            "Сессия мастера устарела. Нажмите «Новое правило» ещё раз.",
            alert=True,
        )

    service = NannyService(session)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        await state.clear()
        return await _answer(callback, "❌ Устройство не найдено", alert=True)

    rule_data = {
        "name": draft["name"],
        "enabled": True,
        "priority": 100,
        "severity": draft["severity"],
        "match": draft["match"],
        "schedule": preset[1],
        "actions": views.DEFAULT_RULE_ACTIONS,
    }
    try:
        validated = RuleIn(**rule_data).model_dump()
    except ValidationError:
        logger.exception("nanny: правило не прошло валидацию перед сохранением")
        await state.clear()
        return await _answer(callback, "❌ Не удалось проверить правило", alert=True)

    rule = await service.create_rule(device, validated)
    await state.clear()
    await _safe_edit(
        callback, views.build_rule_card(device, rule), kb.rule_card_keyboard(device, rule)
    )
    await _answer(callback, f"✅ Правило «{views.clip(rule.name, 40)}» создано")


@router.callback_query(lambda c: c.data == "nanny_cancel")
async def nanny_cancel(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    data = await state.get_data()
    raw_device_id = data.get("rule_device_id") or data.get("sched_device_id")
    await state.clear()
    if not _is_boss(db_user):
        return await _answer(callback, "⛔ Только для боссов!", alert=True)

    service = NannyService(session)
    device_id = _parse_int(str(raw_device_id)) if raw_device_id is not None else None
    device = None
    if device_id is not None:
        try:
            device = await _owned_device(session, db_user, device_id)
        except NannyNotFoundError:
            device = None
    if device is not None:
        await _render_rules(callback, session, device)
        return await _answer(callback, "Отменено")

    devices = await service.list_devices(db_user.id)
    if len(devices) == 1:
        await _render_device(callback, devices[0])
    else:
        text = (
            views.build_devices_text(devices)
            if devices
            else views.build_no_devices_text()
        )
        await _safe_edit(callback, text, kb.nanny_entry_keyboard(devices))
    await _answer(callback, "Отменено")


# ---------- Расписание ----------


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_schedule:"))
async def nanny_schedule_list(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    await state.clear()
    device_id = _parse_int(callback.data.split(":", 1)[1])
    if device_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device = await _owned_device(session, db_user, device_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Устройство не найдено", alert=True)
    rules = await NannyService(session).list_rules(device.id)
    await _safe_edit(
        callback,
        views.build_schedule_list_text(device, rules),
        kb.schedule_list_keyboard(device, rules),
    )
    await _answer(callback)


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_sched:"))
async def nanny_schedule_open(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device, rule = await _owned_rule(NannyService(session), db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    days, windows = _schedule_from_rule(rule)
    await _save_sched_state(
        state, device, rule, days, windows, NannyStates.nanny_schedule_edit
    )
    await _safe_edit(
        callback,
        views.build_schedule_editor_text(rule, days, windows),
        kb.schedule_editor_keyboard(rule.id, days),
    )
    await _answer(callback)


@router.callback_query(
    lambda c: c.data and c.data.startswith("nanny_sched_day:")
)
async def nanny_schedule_toggle_day(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    rule_id = _parse_int(parts[1])
    day = _parse_int(parts[2])
    if rule_id is None or day is None or not 1 <= day <= 7:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device, rule = await _owned_rule(NannyService(session), db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    days, windows = await _load_sched_state(state, device, rule)
    if day in days:
        days.remove(day)
    else:
        days.append(day)
    days = sorted(set(days))
    await _save_sched_state(
        state, device, rule, days, windows, NannyStates.nanny_schedule_edit
    )
    await _safe_edit(
        callback,
        views.build_schedule_editor_text(rule, days, windows),
        kb.schedule_editor_keyboard(rule.id, days),
    )
    await _answer(callback)


@router.callback_query(
    lambda c: c.data and c.data.startswith("nanny_sched_allday:")
)
async def nanny_schedule_allday(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device, rule = await _owned_rule(NannyService(session), db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    days, _windows = await _load_sched_state(state, device, rule)
    windows: list[dict[str, str]] = []
    await _save_sched_state(
        state, device, rule, days, windows, NannyStates.nanny_schedule_edit
    )
    await _safe_edit(
        callback,
        views.build_schedule_editor_text(rule, days, windows),
        kb.schedule_editor_keyboard(rule.id, days),
    )
    await _answer(callback, "🕐 Весь день")


@router.callback_query(
    lambda c: c.data and c.data.startswith("nanny_sched_always:")
)
async def nanny_schedule_always(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device, rule = await _owned_rule(NannyService(session), db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    days: list[int] = []
    windows: list[dict[str, str]] = []
    await _save_sched_state(
        state, device, rule, days, windows, NannyStates.nanny_schedule_edit
    )
    await _safe_edit(
        callback,
        views.build_schedule_editor_text(rule, days, windows),
        kb.schedule_editor_keyboard(rule.id, days),
    )
    await _answer(callback, "♾ Без ограничений")


@router.callback_query(
    lambda c: c.data and c.data.startswith("nanny_sched_windows:")
)
async def nanny_schedule_windows_ask(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    try:
        device, rule = await _owned_rule(NannyService(session), db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    days, windows = await _load_sched_state(state, device, rule)
    await _save_sched_state(
        state, device, rule, days, windows, NannyStates.nanny_schedule_windows
    )
    await _safe_edit(
        callback, views.schedule_windows_prompt(rule, days), kb.cancel_keyboard()
    )
    await _answer(callback)


@router.message(StateFilter(NannyStates.nanny_schedule_windows))
async def nanny_schedule_windows_input(
    message: types.Message,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not _is_boss(db_user):
        await state.clear()
        return
    data = await state.get_data()
    device_id = _parse_int(str(data.get("sched_device_id") or ""))
    rule_id = _parse_int(str(data.get("sched_rule_id") or ""))
    if device_id is None or rule_id is None:
        await state.clear()
        await message.answer(
            "Сессия устарела. Откройте «🎓 Учёба» → «Расписание» заново.",
            parse_mode="HTML",
        )
        return
    service = NannyService(session)
    try:
        device, rule = await _owned_rule(service, db_user, rule_id)
    except NannyNotFoundError:
        await state.clear()
        await message.answer("❌ Правило не найдено", parse_mode="HTML")
        return

    try:
        windows = views.parse_windows_input(message.text or "")
    except ValueError as e:
        await message.answer(
            f"❌ {views.esc(str(e))}\nПопробуйте ещё раз:",
            reply_markup=kb.cancel_keyboard(),
            parse_mode="HTML",
        )
        return

    days = [int(d) for d in data.get("sched_days") or [] if isinstance(d, int)]
    await _save_sched_state(
        state, device, rule, days, windows, NannyStates.nanny_schedule_edit
    )
    await message.answer(
        views.build_schedule_editor_text(rule, days, windows),
        reply_markup=kb.schedule_editor_keyboard(rule.id, days),
        parse_mode="HTML",
    )


@router.callback_query(lambda c: c.data and c.data.startswith("nanny_sched_done:"))
async def nanny_schedule_done(
    callback: types.CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    db_user: User,
):
    if not await _ensure_boss(callback, db_user):
        return
    rule_id = _parse_int(callback.data.split(":", 1)[1])
    if rule_id is None:
        return await _answer(callback, "❌ Неверные данные", alert=True)
    service = NannyService(session)
    try:
        device, rule = await _owned_rule(service, db_user, rule_id)
    except NannyNotFoundError:
        return await _answer(callback, "❌ Правило не найдено", alert=True)
    days, windows = await _load_sched_state(state, device, rule)
    schedule = views.build_schedule_payload(days, windows)
    await service.update_rule(device, rule, {"schedule": schedule})
    await state.clear()
    await _safe_edit(
        callback, views.build_rule_card(device, rule), kb.rule_card_keyboard(device, rule)
    )
    await _answer(callback, "✅ Расписание сохранено")
