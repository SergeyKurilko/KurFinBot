"""Pydantic-схемы протокола StrictNanny (агент и родительский API)."""
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

SEVERITIES = ("info", "warn", "alert")
CONDITION_FIELDS = {
    "process",
    "exe_path_re",
    "window_title_re",
    "url_host",
    "url_path_re",
    "video_playing",
    "min_duration_s",
}
SCREENSHOT_FIELDS = {"mode", "max_width", "quality"}
ACTIONS_FIELDS = {"notify", "screenshot", "cooldown_s", "aggregate_s"}
DEFAULT_SCREENSHOT_MODE = "window_monitor"

_HOTKEY_MODIFIERS = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "win": "win",
    "windows": "win",
    "meta": "win",
    "super": "win",
}
_HOTKEY_NAMED_KEYS = {
    "space": "space",
    "tab": "tab",
    "enter": "enter",
    "return": "enter",
    "esc": "esc",
    "escape": "esc",
    "backspace": "backspace",
    "delete": "delete",
    "del": "delete",
    "insert": "insert",
    "ins": "insert",
    "home": "home",
    "end": "end",
    "pageup": "pageup",
    "pgup": "pageup",
    "pagedown": "pagedown",
    "pgdn": "pagedown",
    "left": "left",
    "up": "up",
    "right": "right",
    "down": "down",
}


def normalize_hotkey(value: Any) -> str:
    """Проверяет и нормализует хоткей в формате агента (ctrl+alt+shift+y)."""
    if not isinstance(value, str):
        raise ValueError("Хоткей должен быть строкой")
    text = value.strip().lower()
    if not text:
        raise ValueError("Хоткей не должен быть пустым")
    if len(text) > 64:
        raise ValueError("Хоткей должен быть не длиннее 64 символов")
    parts = [part.strip() for part in re.split(r"\s*\+\s*", text)]
    if not parts or any(not part for part in parts):
        raise ValueError("Некорректная запись хоткея")
    key_token = parts[-1]
    modifier_tokens = parts[:-1]
    if not modifier_tokens:
        raise ValueError("Хоткей должен содержать модификатор (ctrl/alt/shift/win)")
    modifiers: set[str] = set()
    for token in modifier_tokens:
        canonical_mod = _HOTKEY_MODIFIERS.get(token)
        if canonical_mod is None:
            raise ValueError(f"Неизвестный модификатор хоткея: {token}")
        if canonical_mod in modifiers:
            raise ValueError(f"Модификатор повторяется: {token}")
        modifiers.add(canonical_mod)
    if len(key_token) == 1 and (
        (key_token.isalpha() and key_token.isascii()) or key_token.isdigit()
    ):
        key_canonical = key_token
    elif re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", key_token):
        key_canonical = key_token
    else:
        key_canonical = _HOTKEY_NAMED_KEYS.get(key_token)
        if key_canonical is None:
            raise ValueError(f"Неизвестная клавиша хоткея: {key_token}")
    ordered = [name for name in ("ctrl", "alt", "shift", "win") if name in modifiers]
    return "+".join([*ordered, key_canonical])


# ---------- Валидаторы тел правил ----------


def _check_hhmm(value: Any, field_name: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(
        r"([01]\d|2[0-3]):[0-5]\d", value
    ):
        raise ValueError(f"{field_name}: ожидается время в формате HH:MM")


def _check_regex(pattern: Any, field_name: str) -> None:
    if not isinstance(pattern, str) or not pattern or len(pattern) > 300:
        raise ValueError(
            f"{field_name}: ожидается непустая строка-регулярка (до 300 символов)"
        )
    try:
        re.compile(pattern)
    except re.error as e:
        raise ValueError(f"{field_name}: некорректная регулярка ({e})")


def _check_str_list(
    value: Any, field_name: str, max_len: int = 100, max_items: int = 50
) -> None:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{field_name}: ожидается непустой список строк")
    if len(value) > max_items:
        raise ValueError(f"{field_name}: слишком много значений (максимум {max_items})")
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > max_len:
            raise ValueError(
                f"{field_name}: каждый элемент — непустая строка до {max_len} символов"
            )


def validate_condition(cond: Any, where: str) -> dict:
    if not isinstance(cond, dict) or not cond:
        raise ValueError(f"{where}: условие должно быть непустым объектом")
    unknown = set(cond) - CONDITION_FIELDS
    if unknown:
        raise ValueError(f"{where}: неизвестные поля: {', '.join(sorted(unknown))}")
    if "process" in cond:
        _check_str_list(cond["process"], f"{where}.process")
    if "url_host" in cond:
        _check_str_list(cond["url_host"], f"{where}.url_host")
    for field in ("exe_path_re", "window_title_re", "url_path_re"):
        if field in cond:
            _check_regex(cond[field], f"{where}.{field}")
    if "video_playing" in cond and not isinstance(cond["video_playing"], bool):
        raise ValueError(f"{where}.video_playing: ожидается true/false")
    if "min_duration_s" in cond:
        value = cond["min_duration_s"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"{where}.min_duration_s: ожидается неотрицательное число")
    return cond


def validate_match(value: Any) -> dict:
    if not isinstance(value, dict) or not value:
        raise ValueError("match не должен быть пустым")
    if "any_of" in value:
        if set(value) != {"any_of"}:
            raise ValueError("match: any_of нельзя смешивать с другими полями")
        any_of = value["any_of"]
        if not isinstance(any_of, list) or not any_of:
            raise ValueError("match.any_of: ожидается непустой список условий")
        if len(any_of) > 20:
            raise ValueError("match.any_of: слишком много условий (максимум 20)")
        for index, cond in enumerate(any_of):
            validate_condition(cond, f"match.any_of[{index}]")
        return value
    return validate_condition(value, "match")


def validate_schedule(value: Any) -> dict:
    if not isinstance(value, dict):
        raise ValueError("schedule: ожидается объект")
    if not value:
        return {}
    unknown = set(value) - {"days", "windows"}
    if unknown:
        raise ValueError(f"schedule: неизвестные поля: {', '.join(sorted(unknown))}")
    days = value.get("days")
    if days is not None:
        if not isinstance(days, list) or not days:
            raise ValueError("schedule.days: ожидается непустой список дней 1..7")
        for day in days:
            if isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= 7:
                raise ValueError(
                    "schedule.days: дни — целые числа 1..7 (1 = понедельник)"
                )
    windows = value.get("windows")
    if windows is not None:
        if not isinstance(windows, list):
            raise ValueError("schedule.windows: ожидается список интервалов")
        for index, window in enumerate(windows):
            if not isinstance(window, dict) or set(window) != {"start", "end"}:
                raise ValueError(
                    f"schedule.windows[{index}]: ожидается {{start: HH:MM, end: HH:MM}}"
                )
            _check_hhmm(window["start"], f"schedule.windows[{index}].start")
            _check_hhmm(window["end"], f"schedule.windows[{index}].end")
    return value


def validate_actions(value: Any) -> dict:
    if not isinstance(value, dict):
        raise ValueError("actions: ожидается объект")
    if not value:
        return {}
    unknown = set(value) - ACTIONS_FIELDS
    if unknown:
        raise ValueError(f"actions: неизвестные поля: {', '.join(sorted(unknown))}")

    notify = value.get("notify")
    if notify is not None:
        if not isinstance(notify, list) or any(
            not isinstance(item, str) for item in notify
        ):
            raise ValueError("actions.notify: ожидается список строк")

    screenshot = value.get("screenshot")
    if screenshot is not None:
        if not isinstance(screenshot, dict):
            raise ValueError("actions.screenshot: ожидается объект или null")
        unknown_ss = set(screenshot) - SCREENSHOT_FIELDS
        if unknown_ss:
            raise ValueError(
                f"actions.screenshot: неизвестные поля: {', '.join(sorted(unknown_ss))}"
            )
        max_width = screenshot.get("max_width")
        if max_width is not None and (
            isinstance(max_width, bool)
            or not isinstance(max_width, int)
            or not 100 <= max_width <= 4000
        ):
            raise ValueError("actions.screenshot.max_width: целое 100..4000")
        quality = screenshot.get("quality")
        if quality is not None and (
            isinstance(quality, bool)
            or not isinstance(quality, int)
            or not 20 <= quality <= 95
        ):
            raise ValueError("actions.screenshot.quality: целое 20..95")

    for field in ("cooldown_s", "aggregate_s"):
        timing = value.get(field)
        if timing is not None and (
            isinstance(timing, bool)
            or not isinstance(timing, (int, float))
            or timing < 0
            or timing > 86400
        ):
            raise ValueError(f"actions.{field}: число 0..86400")
    return value


# ---------- Агент ----------


class PairRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=32)
    name: str | None = Field(None, max_length=100)
    hostname: str | None = Field(None, max_length=100)
    os: str | None = Field(None, max_length=100)
    agent_version: str | None = Field(None, max_length=32)


class HeartbeatIn(BaseModel):
    status: Literal["watching", "paused", "idle", "error"] | None = None
    current_window: str | None = Field(None, max_length=500)
    current_process: str | None = Field(None, max_length=200)
    agent_version: str | None = Field(None, max_length=32)
    config_version: int | None = Field(None, ge=0)
    clock_skew_s: float | None = Field(None, ge=-86400, le=86400)


class CommandAckIn(BaseModel):
    status: Literal["done", "failed"]
    result: dict[str, Any] | None = None


class NannyEventIn(BaseModel):
    uid: str = Field(..., min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    ts: datetime
    tz_offset_min: int | None = Field(None, ge=-840, le=840)
    rule_id: int | None = Field(None, ge=1)
    kind: str = Field(
        "event", min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_]*$"
    )
    process: str | None = Field(None, max_length=200)
    exe_path: str | None = Field(None, max_length=500)
    window_title: str | None = Field(None, max_length=500)
    url: str | None = Field(None, max_length=1000)
    domain: str | None = Field(None, max_length=255)
    video_title: str | None = Field(None, max_length=500)
    duration_s: float | None = Field(None, ge=0, le=7 * 24 * 3600)
    severity: Literal["info", "warn", "alert"] | None = None
    notify: bool = True


# ---------- Родитель ----------


class RuleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    enabled: bool = True
    priority: int = Field(100, ge=0, le=10000)
    severity: Literal["info", "warn", "alert"] = "warn"
    match: dict[str, Any] = Field(...)
    schedule: dict[str, Any] = Field(default_factory=dict)
    actions: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Название правила не должно быть пустым")
        return value

    @field_validator("match")
    @classmethod
    def _check_match(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_match(value)

    @field_validator("schedule")
    @classmethod
    def _check_schedule(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_schedule(value)

    @field_validator("actions")
    @classmethod
    def _check_actions(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_actions(value)


class RuleUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    enabled: bool | None = None
    priority: int | None = Field(None, ge=0, le=10000)
    severity: Literal["info", "warn", "alert"] | None = None
    match: dict[str, Any] | None = None
    schedule: dict[str, Any] | None = None
    actions: dict[str, Any] | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Название правила не должно быть пустым")
        return value

    @field_validator("match")
    @classmethod
    def _check_match(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else validate_match(value)

    @field_validator("schedule")
    @classmethod
    def _check_schedule(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else validate_schedule(value)

    @field_validator("actions")
    @classmethod
    def _check_actions(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else validate_actions(value)


class PauseRequest(BaseModel):
    """minutes=null — выключить наблюдение до ручного включения."""

    minutes: int | None = Field(None, ge=1, le=60 * 24 * 7)


# ---------- Настройки устройства ----------


class ScreenshotSettingsUpdate(BaseModel):
    mode: Literal["window_monitor", "primary_monitor"] | None = None
    max_width: int | None = Field(None, ge=100, le=4000)
    quality: int | None = Field(None, ge=20, le=95)


class DeviceSettingsUpdate(BaseModel):
    """Частичное обновление настроек устройства (незаданные поля сохраняются)."""

    hotkey: str | None = Field(None, max_length=64)
    heartbeat_s: float | None = Field(None, ge=5, le=300)
    command_poll_s: float | None = Field(None, ge=1, le=25)
    config_poll_s: float | None = Field(None, ge=5, le=300)
    idle_s: float | None = Field(None, ge=30, le=86400)
    observe_interval_s: float | None = Field(None, ge=0.25, le=5)
    screenshot: ScreenshotSettingsUpdate | None = None

    @field_validator("hotkey")
    @classmethod
    def _check_hotkey(cls, value: str | None) -> str | None:
        return None if value is None else normalize_hotkey(value)
