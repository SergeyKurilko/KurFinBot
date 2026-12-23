"""
Тексты и преобразования для бот-интерфейса StrictNanny (M2).

Все пользовательские данные экранируются (HTML), время — по Москве.
"""
from __future__ import annotations

import html
import re
from collections import Counter
from datetime import datetime, time, timedelta
from typing import Any

from services.nanny_notifier import format_duration
from utils.time_utils import now_msk

SEVERITY_ICONS = {"info": "ℹ️", "warn": "⚠️", "alert": "🚨"}
SEVERITY_LABELS = {"info": "инфо", "warn": "предупреждение", "alert": "тревога"}
DAYS_SHORT = {1: "Пн", 2: "Вт", 3: "Ср", 4: "Чт", 5: "Пт", 6: "Сб", 7: "Вс"}
STATUS_LABELS = {
    "watching": "наблюдение",
    "paused": "пауза",
    "idle": "учащийся не за ПК",
    "error": "ошибка агента",
}
HEARTBEAT_ONLINE_SECONDS = 90
TEXT_LIMIT = 3900
EVENTS_PAGE_SIZE = 8

# Шаблоны правил для мастера создания
RULE_TEMPLATES: dict[str, tuple[str, dict[str, Any] | None]] = {
    "youtube": (
        "🎬 YouTube (видео)",
        {
            "any_of": [
                {
                    "url_host": [
                        "youtube.com",
                        "www.youtube.com",
                        "m.youtube.com",
                        "youtu.be",
                    ]
                },
                {"window_title_re": "YouTube"},
            ]
        },
    ),
    "steam": (
        "🎮 Steam / игры (процесс Steam)",
        {"process": ["steam.exe", "steamwebhelper.exe"]},
    ),
    "browser": (
        "🌐 Браузер (Chrome / Edge / Firefox / …)",
        {
            "process": [
                "chrome.exe",
                "msedge.exe",
                "firefox.exe",
                "opera.exe",
                "brave.exe",
                "yandex.exe",
            ]
        },
    ),
    "process": ("✍️ Свой процесс", None),
    "window": ("✍️ Своё окно (фрагмент заголовка)", None),
}

SCHEDULE_PRESETS: dict[str, tuple[str, dict[str, Any]]] = {
    "always": ("Всегда", {}),
    "weekdays_8_14": (
        "Будни 08:00–14:00",
        {"days": [1, 2, 3, 4, 5], "windows": [{"start": "08:00", "end": "14:00"}]},
    ),
    "weekdays_8_22": (
        "Будни 08:00–22:00",
        {"days": [1, 2, 3, 4, 5], "windows": [{"start": "08:00", "end": "22:00"}]},
    ),
    "everyday_8_22": (
        "Каждый день 08:00–22:00",
        {
            "days": [1, 2, 3, 4, 5, 6, 7],
            "windows": [{"start": "08:00", "end": "22:00"}],
        },
    ),
}

DEFAULT_RULE_ACTIONS: dict[str, Any] = {
    "notify": ["telegram"],
    "screenshot": {"max_width": 1280, "quality": 70},
    "cooldown_s": 60,
    "aggregate_s": 30,
}

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_WINDOW_SPLIT_RE = re.compile(r"\s*[-–—]\s*")
MAX_WINDOWS = 8


def esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


def clip(value: Any, limit: int) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


# ---------- Устройство ----------


def device_status(device: Any, now: datetime | None = None) -> tuple[str, str]:
    """Возвращает (иконка, подпись) текущего статуса устройства."""
    now = now or now_msk()
    if not device.monitoring_enabled:
        return "⏸", "наблюдение выключено"
    if device.paused_until is not None and device.paused_until > now:
        minutes_left = max(
            1, int(((device.paused_until - now).total_seconds() + 59) // 60)
        )
        return (
            "⏸",
            f"пауза до {device.paused_until.strftime('%H:%M')} (ещё {minutes_left} мин)",
        )
    if device.last_seen_at is None:
        return "🔴", "ещё не подключался"
    if (now - device.last_seen_at).total_seconds() <= HEARTBEAT_ONLINE_SECONDS:
        return "🟢", f"на связи · {STATUS_LABELS.get(device.status, device.status)}"
    minutes_ago = int((now - device.last_seen_at).total_seconds() // 60)
    return "🔴", f"не на связи {minutes_ago} мин"


def is_device_paused(device: Any, now: datetime | None = None) -> bool:
    now = now or now_msk()
    if not device.monitoring_enabled:
        return True
    return device.paused_until is not None and device.paused_until > now


def format_last_seen(value: datetime | None, now: datetime | None = None) -> str:
    if value is None:
        return "никогда"
    now = now or now_msk()
    delta = (now - value).total_seconds()
    if delta < 60:
        return "только что"
    if delta < 3600:
        return f"{int(delta // 60)} мин назад ({value.strftime('%H:%M')})"
    if value.date() == now.date():
        return f"в {value.strftime('%H:%M')}"
    return value.strftime("%d.%m %H:%M")


def build_device_card(device: Any, now: datetime | None = None) -> str:
    now = now or now_msk()
    icon, status_text = device_status(device, now)
    lines = [f"🎓 <b>StrictNanny</b> · {esc(device.name)}", ""]
    lines.append(f"{icon} Статус: {esc(status_text)}")

    system_parts = []
    if device.os:
        system_parts.append(esc(clip(device.os, 40)))
    if device.agent_version:
        system_parts.append(f"агент {esc(clip(device.agent_version, 20))}")
    if device.hostname and device.hostname != device.name:
        system_parts.append(esc(clip(device.hostname, 40)))
    if system_parts:
        lines.append("🖥 " + " · ".join(system_parts))

    lines.append(
        f"🕒 Последняя активность: {esc(format_last_seen(device.last_seen_at, now))}"
    )
    if device.last_process or device.last_window:
        parts = []
        if device.last_process:
            parts.append(f"<code>{esc(clip(device.last_process, 40))}</code>")
        if device.last_window:
            parts.append(f"«{esc(clip(device.last_window, 80))}»")
        lines.append("🪟 " + " — ".join(parts))
    lines.append(f"⚙️ Версия конфига: {device.config_version}")
    return "\n".join(lines)


def build_devices_text(devices: list[Any], now: datetime | None = None) -> str:
    now = now or now_msk()
    lines = ["📱 <b>Устройства</b>", ""]
    for device in devices:
        icon, status_text = device_status(device, now)
        lines.append(f"{icon} <b>{esc(device.name)}</b> — {esc(status_text)}")
    lines.append("")
    lines.append("Выберите устройство или привяжите новое.")
    return "\n".join(lines)


def build_no_devices_text() -> str:
    return (
        "📱 <b>Устройства</b>\n\n"
        "Пока ни один ПК не привязан.\n\n"
        "Нажмите «➕ Привязать ПК» — бот выдаст одноразовый код. "
        "Введите его в агенте StrictNanny на компьютере учащегося."
    )


def build_pairing_text(
    key: str,
    expires_at: datetime,
    has_devices: bool = False,
    *,
    server_url: str | None = None,
) -> str:
    lines = [
        "🔐 <b>Ключ привязки ПК</b>",
        "",
        f"<code>{esc(key)}</code>",
        "",
    ]
    if server_url:
        lines.append(f"🌐 Сервер: <code>{esc(server_url)}</code>")
    lines.extend(
        [
            "Скопируйте ключ целиком (в нём уже есть адрес сервера) и выполните "
            "на ПК учащегося:",
            "<code>python -m strictnanny pair &lt;КЛЮЧ&gt;</code>",
            f"Ключ одноразовый и действует до {expires_at.strftime('%H:%M')} (15 мин).",
        ]
    )
    if has_devices:
        lines.append("")
        lines.append("Новый ключ отменяет предыдущий неиспользованный ключ.")
    return "\n".join(lines)


def build_pause_text(device: Any, now: datetime | None = None) -> str:
    now = now or now_msk()
    icon, status_text = device_status(device, now)
    lines = [
        f"⏸ <b>Пауза · {esc(device.name)}</b>",
        "",
        f"Сейчас: {icon} {esc(status_text)}",
        "",
        "На сколько приостановить наблюдение? Агент получит команду сразу "
        "(или при следующем выходе на связь).",
    ]
    return "\n".join(lines)


# ---------- Правила ----------


def _condition_text(cond: dict[str, Any]) -> str:
    parts = []
    if cond.get("process"):
        parts.append("процесс: " + ", ".join(map(str, cond["process"])))
    if cond.get("exe_path_re"):
        parts.append(f"путь ~ /{cond['exe_path_re']}/")
    if cond.get("window_title_re"):
        parts.append(f"заголовок ~ /{cond['window_title_re']}/")
    if cond.get("url_host"):
        parts.append("сайт: " + ", ".join(map(str, cond["url_host"])))
    if cond.get("url_path_re"):
        parts.append(f"URL-путь ~ /{cond['url_path_re']}/")
    if "video_playing" in cond:
        parts.append("видео играет" if cond["video_playing"] else "видео не играет")
    if "min_duration_s" in cond:
        parts.append("дольше " + format_duration(cond["min_duration_s"]))
    return "; ".join(parts) or "—"


def humanize_match(match: dict[str, Any]) -> str:
    if not match:
        return "—"
    if "any_of" in match and isinstance(match["any_of"], list):
        conditions = [_condition_text(c) for c in match["any_of"]]
        return " ИЛИ ".join(conditions) or "—"
    return _condition_text(match)


def humanize_schedule(schedule: dict[str, Any] | None) -> str:
    schedule = schedule or {}
    days = sorted({int(d) for d in schedule.get("days") or [] if 1 <= int(d) <= 7})
    windows = schedule.get("windows") or []
    if not days and not windows:
        return "всегда"

    if days == [1, 2, 3, 4, 5, 6, 7] or not days:
        days_text = "ежедневно"
    else:
        days_text = ", ".join(DAYS_SHORT[d] for d in days)

    if not windows:
        return f"{days_text} · весь день"
    windows_text = ", ".join(f"{w['start']}–{w['end']}" for w in windows)
    return f"{days_text} · {windows_text}"


def humanize_actions(actions: dict[str, Any] | None) -> str:
    actions = actions or {}
    parts = []
    notify = actions.get("notify") or []
    if notify:
        parts.append("🔔 " + ", ".join(map(str, notify)))
    else:
        parts.append("🔕 без уведомлений")
    screenshot = actions.get("screenshot")
    if isinstance(screenshot, dict):
        max_width = screenshot.get("max_width", 1280)
        quality = screenshot.get("quality", 70)
        parts.append(f"📸 скриншот ≤{max_width}px, q{quality}")
    else:
        parts.append("без скриншота")
    if actions.get("cooldown_s"):
        parts.append(f"не чаще раза в {format_duration(actions['cooldown_s'])}")
    if actions.get("aggregate_s"):
        parts.append(f"серия за {format_duration(actions['aggregate_s'])}")
    return " · ".join(parts)


def build_rules_text(device: Any, rules: list[Any], now: datetime | None = None) -> str:
    lines = [f"⚙️ <b>Правила · {esc(device.name)}</b>", ""]
    if not rules:
        lines.append(
            "Правил пока нет. Создайте первое — например, «YouTube — видео»."
        )
        return "\n".join(lines)
    for index, rule in enumerate(rules, start=1):
        icon = SEVERITY_ICONS.get(rule.severity, "ℹ️")
        state = "включено" if rule.enabled else "выключено"
        lines.append(
            f"{index}. {icon} <b>{esc(clip(rule.name, 60))}</b> · {state}\n"
            f"   {esc(clip(humanize_match(_json_loads(rule.match_json)), 120))}"
        )
    return "\n".join(lines)


def build_rule_card(device: Any, rule: Any) -> str:
    match = _json_loads(rule.match_json)
    schedule = _json_loads(rule.schedule_json)
    actions = _json_loads(rule.actions_json)
    icon = SEVERITY_ICONS.get(rule.severity, "ℹ️")
    lines = [
        f"{icon} <b>{esc(rule.name)}</b>",
        f"💻 Устройство: {esc(device.name)}",
        "",
        f"Статус: {'включено' if rule.enabled else 'выключено'} · "
        f"приоритет {rule.priority} · "
        f"важность: {SEVERITY_LABELS.get(rule.severity, esc(rule.severity))}",
        f"🎯 Условие: {esc(humanize_match(match))}",
        f"🗓 Когда: {esc(humanize_schedule(schedule))}",
        f"⚡ Действия: {esc(humanize_actions(actions))}",
    ]
    return "\n".join(lines)


def build_rule_delete_confirm(rule: Any) -> str:
    return (
        f"🗑 <b>Удалить правило «{esc(rule.name)}»?</b>\n\n"
        "Агент перестанет его отслеживать. Действие нельзя отменить."
    )


def rule_name_prompt() -> str:
    return (
        "➕ <b>Новое правило</b>\n\n"
        "Шаг 1/4. Как назвать правило?\n"
        "Напишите название, например: <code>YouTube — видео</code>"
    )


def rule_match_prompt(name: str) -> str:
    return (
        f"➕ <b>Новое правило · {esc(name)}</b>\n\n"
        "Шаг 2/4. Что отслеживать?\n"
        "Выберите шаблон или задайте своё условие."
    )


def rule_process_prompt() -> str:
    return (
        "Напишите имена процессов через запятую.\n"
        "Пример: <code>steam.exe, game.exe</code>"
    )


def rule_window_prompt() -> str:
    return (
        "Напишите фрагмент заголовка окна.\n"
        "Пример: <code>YouTube</code> или <code>Steam</code>"
    )


def rule_severity_prompt(name: str, match: dict[str, Any]) -> str:
    return (
        f"➕ <b>Новое правило · {esc(name)}</b>\n\n"
        f"Условие: {esc(humanize_match(match))}\n\n"
        "Шаг 3/4. Насколько важное событие?"
    )


def rule_schedule_prompt(name: str, severity: str) -> str:
    return (
        f"➕ <b>Новое правило · {esc(name)}</b>\n\n"
        f"Важность: {SEVERITY_ICONS.get(severity, 'ℹ️')} "
        f"{esc(SEVERITY_LABELS.get(severity, severity))}\n\n"
        "Шаг 4/4. Когда правило должно срабатывать?\n"
        "(Расписание можно изменить позже.)"
    )


# ---------- Расписание ----------


def build_schedule_list_text(device: Any, rules: list[Any]) -> str:
    lines = [f"🗓 <b>Расписание · {esc(device.name)}</b>", ""]
    if not rules:
        lines.append("Правил пока нет — сначала создайте правило.")
        return "\n".join(lines)
    for rule in rules:
        sched = _json_loads(rule.schedule_json)
        lines.append(
            f"• <b>{esc(clip(rule.name, 60))}</b> — {esc(humanize_schedule(sched))}"
        )
    lines.append("")
    lines.append("Выберите правило, чтобы настроить дни и время.")
    return "\n".join(lines)


def build_schedule_editor_text(
    rule: Any, days: list[int], windows: list[dict[str, str]]
) -> str:
    schedule = build_schedule_payload(days, windows)
    days_sorted = sorted(set(days))
    days_line = (
        ", ".join(DAYS_SHORT[d] for d in days_sorted)
        if days_sorted
        else "не выбраны (работает каждый день)"
    )
    windows_line = (
        ", ".join(f"{w['start']}–{w['end']}" for w in windows)
        if windows
        else "весь день"
    )
    return (
        f"🗓 <b>Расписание · {esc(rule.name)}</b>\n\n"
        f"Итог: {esc(humanize_schedule(schedule))}\n"
        f"Дни: {esc(days_line)}\n"
        f"Окна: {esc(windows_line)}\n\n"
        "Нажимайте на дни, чтобы переключить. «Всегда» — без ограничений, "
        "«Задать окна» — ввести интервалы вручную."
    )


def schedule_windows_prompt(rule: Any, days: list[int]) -> str:
    days_line = (
        ", ".join(DAYS_SHORT[d] for d in sorted(set(days)))
        if days
        else "каждый день"
    )
    return (
        f"🕐 <b>Окна времени · {esc(rule.name)}</b>\n"
        f"Дни: {esc(days_line)}\n\n"
        "Напишите интервалы через запятую в формате ЧЧ:ММ-ЧЧ:ММ.\n"
        "Пример: <code>08:00-14:00, 15:00-21:00</code>\n"
        "Можно указать до 8 интервалов."
    )


def parse_windows_input(text: str) -> list[dict[str, str]]:
    """Парсит «08:00-14:00, 15:00-21:00» в список окон; бросает ValueError."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("Пустое значение. Укажите хотя бы один интервал.")
    parts = [p.strip() for p in raw.replace("\n", ",").split(",") if p.strip()]
    if not parts:
        raise ValueError("Не найдено ни одного интервала.")
    if len(parts) > MAX_WINDOWS:
        raise ValueError(f"Слишком много интервалов (максимум {MAX_WINDOWS}).")

    windows: list[dict[str, str]] = []
    for part in parts:
        pieces = _WINDOW_SPLIT_RE.split(part.strip())
        if len(pieces) != 2 or not all(_HHMM_RE.match(p) for p in pieces):
            raise ValueError(
                f"Неверный интервал «{clip(part, 30)}». Формат: ЧЧ:ММ-ЧЧ:ММ"
            )
        start, end = pieces
        if start >= end:
            raise ValueError(f"Интервал «{start}–{end}»: конец должен быть позже начала.")
        windows.append({"start": start, "end": end})
    windows.sort(key=lambda w: w["start"])
    return windows


def build_schedule_payload(
    days: list[int], windows: list[dict[str, str]]
) -> dict[str, Any]:
    """Собирает объект schedule для API; пустой dict = «всегда»."""
    days_sorted = sorted({int(d) for d in days if 1 <= int(d) <= 7})
    windows_clean = [
        {"start": w["start"], "end": w["end"]} for w in windows if w
    ]
    if not days_sorted and not windows_clean:
        return {}
    if windows_clean and not days_sorted:
        days_sorted = [1, 2, 3, 4, 5, 6, 7]
    result: dict[str, Any] = {}
    if days_sorted:
        result["days"] = days_sorted
    if windows_clean:
        result["windows"] = windows_clean
    return result


def compute_pause_minutes_until_tomorrow(now: datetime | None = None) -> int:
    """«До завтра» — пауза до 07:00 следующего дня по Москве."""
    now = now or now_msk()
    target = datetime.combine(now.date() + timedelta(days=1), time(7, 0))
    return max(1, int(((target - now).total_seconds() + 59) // 60))


# ---------- События ----------


def _event_title(event: Any) -> str:
    if event.rule_name:
        return event.rule_name
    if event.kind == "tamper":
        return "Проверка защиты"
    if event.kind == "screenshot":
        return "Снимок экрана по запросу"
    return "StrictNanny"


def build_event_line(event: Any) -> str:
    """Одна запись журнала в 1–3 строки HTML."""
    icon = "🛡" if event.kind == "tamper" else SEVERITY_ICONS.get(
        event.severity, "ℹ️"
    )
    ts = event.ts_msk.strftime("%d.%m %H:%M") if event.ts_msk else "--"
    lines = [f"🕒 {ts} {icon} <b>{esc(clip(_event_title(event), 50))}</b>"]

    if event.process or event.window_title:
        parts = []
        if event.process:
            parts.append(f"<code>{esc(clip(event.process, 30))}</code>")
        if event.window_title:
            parts.append(f"«{esc(clip(event.window_title, 70))}»")
        lines.append("🖥 " + " — ".join(parts))

    details = []
    if event.video_title:
        details.append(f"🎬 {esc(clip(event.video_title, 50))}")
    link = event.domain or event.url
    if link:
        details.append(f"🔗 {esc(clip(link, 60))}")
    if event.duration_s:
        details.append(f"⏱ {esc(format_duration(event.duration_s))}")
    if details:
        lines.append(" · ".join(details))
    return "\n".join(lines)


def build_events_text(
    device: Any,
    events: list[Any],
    total: int,
    offset: int,
    today: bool,
    page_size: int = EVENTS_PAGE_SIZE,
) -> str:
    title = f"📜 <b>События · {esc(device.name)}</b>"
    if today:
        title += " · за сегодня"
    if not events:
        body = "Событий нет." if total == 0 else "На этой странице событий нет."
        return f"{title}\n\n{body}"

    blocks = [build_event_line(event) for event in events]
    shown_from = offset + 1
    shown_to = offset + len(events)
    header = f"{title}\nПоказано {shown_from}–{shown_to} из {total}"

    # обрезаем хвост, если не влезаем в лимит сообщения
    selected: list[str] = []
    current_len = len(header)
    for block in blocks:
        if current_len + len(block) + 2 > TEXT_LIMIT:
            break
        selected.append(block)
        current_len += len(block) + 2
    if not selected:
        selected = [blocks[0][:TEXT_LIMIT]]
    return header + "\n\n" + "\n\n".join(selected)


# ---------- Служебное ----------


def _json_loads(raw: str | None) -> dict[str, Any]:
    import json

    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def build_daily_digest_text(
    device: Any,
    events: list[Any],
    day: datetime,
    now: datetime | None = None,
) -> str:
    """Дневной дайджест по событиям устройства (events уже за нужный день)."""
    now = now or now_msk()
    icon, status_text = device_status(device, now)
    title = (
        f"📊 <b>Удаленный контроль за {day.strftime('%d.%m.%Y')}</b>\n"
        f"💻 {esc(device.name)} · {icon} {esc(status_text)}"
    )
    if not events:
        return f"{title}\n\nСобытий за сегодня нет 👍"

    severity_counts = Counter(event.severity for event in events)
    lines = [title, f"Всего событий: {len(events)}"]

    sev_parts = []
    for sev in ("alert", "warn", "info"):
        count = severity_counts.get(sev, 0)
        if count:
            sev_parts.append(f"{SEVERITY_ICONS.get(sev, 'ℹ️')} {count}")
    if sev_parts:
        lines.append("  " + " · ".join(sev_parts))

    rule_counts: Counter[str] = Counter()
    rule_durations: Counter[str] = Counter()
    process_counts: Counter[str] = Counter()
    domain_counts: Counter[str] = Counter()
    video_counts: Counter[str] = Counter()
    tamper_count = 0
    for event in events:
        title_key = _event_title(event)
        rule_counts[title_key] += 1
        if event.duration_s:
            rule_durations[title_key] += event.duration_s
        if event.process:
            process_counts[event.process] += 1
        if event.domain:
            domain_counts[event.domain] += 1
        if event.video_title:
            video_counts[event.video_title] += 1
        if event.kind == "tamper":
            tamper_count += 1

    lines.append("")
    lines.append("<b>По правилам:</b>")
    for name, count in rule_counts.most_common(6):
        suffix = ""
        if rule_durations.get(name):
            suffix = f" ({format_duration(rule_durations[name])})"
        lines.append(f"• {esc(clip(name, 60))} — {count}{esc(suffix)}")

    if process_counts:
        lines.append("")
        lines.append(
            "🖥 Программы: "
            + ", ".join(
                f"{esc(clip(name, 30))} ×{count}"
                for name, count in process_counts.most_common(4)
            )
        )
    if domain_counts:
        lines.append(
            "🌐 Сайты: "
            + ", ".join(
                f"{esc(clip(name, 40))} ×{count}"
                for name, count in domain_counts.most_common(4)
            )
        )
    if video_counts:
        lines.append(
            "🎬 Видео: "
            + ", ".join(
                f"«{esc(clip(name, 45))}» ×{count}"
                for name, count in video_counts.most_common(3)
            )
        )
    if tamper_count:
        lines.append(f"🛡 Событий защиты (tamper): {tamper_count}")

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3999].rstrip() + "…"
    return text
