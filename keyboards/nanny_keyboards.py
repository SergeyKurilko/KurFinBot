"""Inline-клавиатуры бот-интерфейса StrictNanny (M2)."""
from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from handlers.nanny_views import (
    DAYS_SHORT,
    EVENTS_PAGE_SIZE,
    RULE_TEMPLATES,
    SCHEDULE_PRESETS,
    SEVERITY_ICONS,
    clip,
    is_device_paused,
)


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _builder(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.row(*row)
    return builder.as_markup()


def _rule_title(rule: Any) -> str:
    icon = SEVERITY_ICONS.get(rule.severity, "ℹ️")
    return f"{icon} {clip(rule.name, 40)}"


# ---------- Вход / устройства ----------


def nanny_entry_keyboard(devices: list[Any]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for device in devices:
        rows.append([_btn(f"💻 {clip(device.name, 40)}", f"nanny_device:{device.id}")])
    rows.append([_btn("➕ Привязать ПК", "nanny_pair")])
    if devices:
        rows.append([_btn("⬅️ Назад", "boss_main_menu")])
    else:
        rows.append([_btn("⬅️ Назад", "boss_main_menu")])
    return _builder(*rows)


def pairing_keyboard(has_devices: bool) -> InlineKeyboardMarkup:
    back = "nanny_devices" if has_devices else "boss_main_menu"
    return _builder([_btn("⬅️ Назад", back)])


def device_keyboard(device: Any, now=None) -> InlineKeyboardMarkup:
    paused = is_device_paused(device, now)
    rows = [
        [
            _btn("📊 Статус", f"nanny_device:{device.id}"),
            _btn("📜 События", f"nanny_events:{device.id}:0:0"),
        ],
        [
            _btn("⚙️ Правила", f"nanny_rules:{device.id}"),
            _btn("🗓 Расписание", f"nanny_schedule:{device.id}"),
        ],
        [
            _btn("▶️ Возобновить", f"nanny_resume:{device.id}")
            if paused
            else _btn("⏸ Пауза", f"nanny_pause_menu:{device.id}"),
            _btn("📸 Снять экран", f"nanny_screenshot:{device.id}"),
        ],
        [_btn("📱 Устройства", "nanny_devices")],
        [_btn("⬅️ Назад", "boss_main_menu")],
    ]
    return _builder(*rows)


def pause_menu_keyboard(device: Any, now=None) -> InlineKeyboardMarkup:
    paused = is_device_paused(device, now)
    rows = [
        [
            _btn("15 мин", f"nanny_pause:{device.id}:15"),
            _btn("30 мин", f"nanny_pause:{device.id}:30"),
            _btn("60 мин", f"nanny_pause:{device.id}:60"),
        ],
        [_btn("🗓 До завтра (07:00)", f"nanny_pause:{device.id}:tomorrow")],
        [_btn("⏹ Выключить наблюдение", f"nanny_pause:{device.id}:off")],
    ]
    if paused:
        rows.append([_btn("▶️ Возобновить сейчас", f"nanny_resume:{device.id}")])
    rows.append([_btn("⬅️ Назад", f"nanny_device:{device.id}")])
    return _builder(*rows)


# ---------- Правила ----------


def rules_keyboard(device: Any, rules: list[Any]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for rule in rules:
        mark = "✅" if rule.enabled else "⏸"
        rows.append([_btn(f"{mark} {_rule_title(rule)}", f"nanny_rule:{rule.id}")])
    rows.append([_btn("➕ Новое правило", f"nanny_rule_new:{device.id}")])
    rows.append([_btn("⬅️ Назад", f"nanny_device:{device.id}")])
    return _builder(*rows)


def rule_card_keyboard(device: Any, rule: Any) -> InlineKeyboardMarkup:
    toggle_text = "⏸ Выключить" if rule.enabled else "▶️ Включить"
    return _builder(
        [
            _btn(toggle_text, f"nanny_rule_toggle:{rule.id}"),
            _btn("🗓 Расписание", f"nanny_sched:{rule.id}"),
        ],
        [_btn("🗑 Удалить", f"nanny_rule_delete:{rule.id}")],
        [_btn("⬅️ К правилам", f"nanny_rules:{device.id}")],
    )


def rule_delete_keyboard(rule: Any) -> InlineKeyboardMarkup:
    return _builder(
        [_btn("✅ Да, удалить", f"nanny_rule_delete_yes:{rule.id}")],
        [_btn("⬅️ Отмена", f"nanny_rule:{rule.id}")],
    )


def cancel_keyboard() -> InlineKeyboardMarkup:
    return _builder([_btn("✖️ Отмена", "nanny_cancel")])


def rule_templates_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [_btn(label, f"nanny_tpl:{key}")]
        for key, (label, _match) in RULE_TEMPLATES.items()
    ]
    rows.append([_btn("✖️ Отмена", "nanny_cancel")])
    return _builder(*rows)


def rule_severity_keyboard() -> InlineKeyboardMarkup:
    return _builder(
        [
            _btn("ℹ️ Инфо", "nanny_sev:info"),
            _btn("⚠️ Предупреждение", "nanny_sev:warn"),
            _btn("🚨 Тревога", "nanny_sev:alert"),
        ],
        [_btn("✖️ Отмена", "nanny_cancel")],
    )


def rule_schedule_presets_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [_btn(label, f"nanny_rsched:{key}")]
        for key, (label, _schedule) in SCHEDULE_PRESETS.items()
    ]
    rows.append([_btn("✖️ Отмена", "nanny_cancel")])
    return _builder(*rows)


# ---------- События ----------


def events_keyboard(
    device_id: int,
    offset: int,
    today: bool,
    page_size: int = EVENTS_PAGE_SIZE,
    total: int = 0,
) -> InlineKeyboardMarkup:
    filter_text = "📅 Все последние" if today else "📅 За сегодня"
    filter_today = 0 if today else 1
    rows = [
        [
            _btn(filter_text, f"nanny_events:{device_id}:0:{filter_today}"),
            _btn("🔄 Обновить", f"nanny_events:{device_id}:{offset}:{1 if today else 0}"),
        ]
    ]
    next_offset = offset + page_size
    if total > next_offset:
        rows.append(
            [
                _btn(
                    "➡️ Ещё",
                    f"nanny_events:{device_id}:{next_offset}:{1 if today else 0}",
                )
            ]
        )
    rows.append([_btn("⬅️ Назад", f"nanny_device:{device_id}")])
    return _builder(*rows)


# ---------- Расписание ----------


def schedule_list_keyboard(device: Any, rules: list[Any]) -> InlineKeyboardMarkup:
    rows = [
        [_btn(f"🗓 {_rule_title(rule)}", f"nanny_sched:{rule.id}")] for rule in rules
    ]
    rows.append([_btn("⬅️ Назад", f"nanny_device:{device.id}")])
    return _builder(*rows)


def schedule_editor_keyboard(rule_id: int, days: list[int]) -> InlineKeyboardMarkup:
    selected = set(days)
    day_buttons = [
        _btn(
            f"{'✅ ' if day in selected else ''}{DAYS_SHORT[day]}",
            f"nanny_sched_day:{rule_id}:{day}",
        )
        for day in range(1, 8)
    ]
    rows = [
        day_buttons[:4],
        day_buttons[4:],
        [
            _btn("♾ Всегда", f"nanny_sched_always:{rule_id}"),
            _btn("🕐 Весь день", f"nanny_sched_allday:{rule_id}"),
        ],
        [_btn("✏️ Задать окна", f"nanny_sched_windows:{rule_id}")],
        [_btn("✅ Сохранить", f"nanny_sched_done:{rule_id}")],
        [_btn("⬅️ Назад", f"nanny_rule:{rule_id}")],
    ]
    return _builder(*rows)
