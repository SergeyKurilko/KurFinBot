"""
Бизнес-логика StrictNanny: пейринг устройств, правила, конфиг, события, команды.
"""
import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database.nanny_models import (
    NannyCommand,
    NannyDevice,
    NannyEvent,
    NannyPairing,
    NannyRule,
)
from repository.nanny_repo import NannyRepository
from utils.time_utils import MOSCOW_TZ, now_msk

logger = logging.getLogger(__name__)

PAIRING_CODE_LENGTH = 8
PAIRING_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIRING_TTL_MINUTES = 15
DEVICE_TOKEN_PREFIX = "sn_"

HEARTBEAT_ONLINE_SECONDS = 90
OFFLINE_ALERT_SECONDS = 300
OFFLINE_ALERT_COOLDOWN_SECONDS = 1800

DEFAULT_HOTKEY = "ctrl+alt+shift+y"
ALLOWED_DEVICE_STATUSES = {"watching", "paused", "idle", "error"}

COMMAND_RELOAD_CONFIG = "reload_config"
COMMAND_SCREENSHOT_NOW = "screenshot_now"
COMMAND_RESTART_AGENT = "restart_agent"


class NannyError(Exception):
    """Ошибка домена StrictNanny; сообщение можно показывать пользователю."""


class NannyNotFoundError(NannyError):
    """Запрошенный объект не найден (или принадлежит другому владельцу)."""


class NannyPairingError(NannyError):
    """Неверный, использованный или просроченный код привязки."""


def default_settings() -> dict[str, Any]:
    return {
        "hotkey": DEFAULT_HOTKEY,
        "heartbeat_s": 30,
        "command_poll_s": 25,
        "config_poll_s": 20,
        "screenshot": {"mode": "window_monitor", "max_width": 1280, "quality": 70},
    }


def hash_device_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return default
    if not isinstance(value, type(default)):
        return default
    return value


def format_duration(seconds: float) -> str:
    total = int(round(seconds))
    if total < 60:
        return f"{total} с"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} мин {sec} с" if sec else f"{minutes} мин"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes:02d} мин"


class NannyService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = NannyRepository(session)

    # ---------- Пейринг ----------

    async def create_pairing_code(
        self, owner_user_id: int, now: datetime | None = None
    ) -> tuple[str, datetime]:
        """Создаёт одноразовый код привязки, инвалидируя прежние активные коды родителя."""
        now = now or now_msk()
        await self.session.execute(
            update(NannyPairing)
            .where(
                NannyPairing.owner_user_id == owner_user_id,
                NannyPairing.used_at.is_(None),
            )
            .values(used_at=now)
        )
        expires_at = now + timedelta(minutes=PAIRING_TTL_MINUTES)

        code = ""
        for _ in range(10):
            candidate = "".join(
                secrets.choice(PAIRING_CODE_ALPHABET)
                for _ in range(PAIRING_CODE_LENGTH)
            )
            if await self.repo.get_pairing_by_code(candidate) is None:
                code = candidate
                break
        if not code:
            raise NannyError("Не удалось сгенерировать код привязки")

        self.session.add(
            NannyPairing(
                code=code,
                owner_user_id=owner_user_id,
                expires_at=expires_at,
                created_at=now,
            )
        )
        await self.session.commit()
        return code, expires_at

    async def pair_device(
        self,
        code: str,
        *,
        name: str | None = None,
        hostname: str | None = None,
        os: str | None = None,
        agent_version: str | None = None,
        now: datetime | None = None,
    ) -> tuple[NannyDevice, str]:
        """Привязывает ПК учащегося по коду. Возвращает устройство и токен (один раз)."""
        now = now or now_msk()
        normalized = (code or "").strip().upper()
        if not normalized:
            raise NannyPairingError("Код привязки не указан")

        pairing = await self.repo.get_pairing_by_code(normalized)
        if pairing is None:
            raise NannyPairingError("Неверный код привязки")
        if pairing.used_at is not None:
            raise NannyPairingError("Код привязки уже использован")
        if pairing.expires_at <= now:
            raise NannyPairingError("Срок действия кода истёк")

        token = DEVICE_TOKEN_PREFIX + secrets.token_urlsafe(32)
        device = NannyDevice(
            owner_user_id=pairing.owner_user_id,
            name=(name or hostname or "ПК ребёнка")[:100],
            token_hash=hash_device_token(token),
            os=os or None,
            hostname=hostname or None,
            agent_version=agent_version or None,
            status="offline",
            monitoring_enabled=True,
            paused_until=None,
            settings_json=_dumps(default_settings()),
            config_version=1,
            created_at=now,
            paired_at=now,
        )
        self.session.add(device)
        pairing.used_at = now
        await self.session.commit()
        await self.session.refresh(device)
        return device, token

    async def authenticate_device(self, token: str) -> NannyDevice | None:
        if not token:
            return None
        return await self.repo.get_device_by_token_hash(hash_device_token(token))

    # ---------- Устройства ----------

    async def list_devices(self, owner_user_id: int) -> list[NannyDevice]:
        return await self.repo.list_devices_by_owner(owner_user_id)

    async def get_device_for_owner(
        self, owner_user_id: int, device_id: int
    ) -> NannyDevice:
        device = await self.repo.get_device(device_id)
        if device is None or device.owner_user_id != owner_user_id:
            raise NannyNotFoundError("Устройство не найдено")
        return device

    @staticmethod
    def is_paused(device: NannyDevice, now: datetime | None = None) -> bool:
        now = now or now_msk()
        if not device.monitoring_enabled:
            return True
        return device.paused_until is not None and device.paused_until > now

    @staticmethod
    def is_online(device: NannyDevice, now: datetime | None = None) -> bool:
        now = now or now_msk()
        if device.last_seen_at is None:
            return False
        return (now - device.last_seen_at).total_seconds() <= HEARTBEAT_ONLINE_SECONDS

    def device_summary(
        self, device: NannyDevice, now: datetime | None = None
    ) -> dict[str, Any]:
        now = now or now_msk()
        paused = self.is_paused(device, now)
        return {
            "id": device.id,
            "name": device.name,
            "status": device.status,
            "online": self.is_online(device, now),
            "monitoring_enabled": bool(device.monitoring_enabled),
            "paused": paused,
            "paused_until": device.paused_until.isoformat()
            if device.paused_until
            else None,
            "last_seen_at": device.last_seen_at.isoformat()
            if device.last_seen_at
            else None,
            "last_seen_seconds_ago": int(
                (now - device.last_seen_at).total_seconds()
            )
            if device.last_seen_at
            else None,
            "last_window": device.last_window,
            "last_process": device.last_process,
            "agent_version": device.agent_version,
            "os": device.os,
            "hostname": device.hostname,
            "config_version": device.config_version,
            "created_at": device.created_at.isoformat()
            if device.created_at
            else None,
            "paired_at": device.paired_at.isoformat() if device.paired_at else None,
        }

    async def heartbeat(
        self,
        device: NannyDevice,
        *,
        status: str | None = None,
        current_window: str | None = None,
        current_process: str | None = None,
        agent_version: str | None = None,
        client_config_version: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Отмечает агента живым. Возвращает служебные поля для ответа API."""
        now = now or now_msk()
        was_offline = device.offline_alerted_at is not None

        device.last_seen_at = now
        if status in ALLOWED_DEVICE_STATUSES:
            device.status = status
        if current_window is not None:
            device.last_window = current_window[:500] or None
        if current_process is not None:
            device.last_process = current_process[:200] or None
        if agent_version:
            device.agent_version = agent_version[:32]
        device.offline_alerted_at = None
        pending = await self.repo.count_pending_commands(device.id)
        await self.session.commit()

        return {
            "server_time": now.isoformat(),
            "config_version": device.config_version,
            "config_changed": client_config_version != device.config_version,
            "pending_commands": pending,
            "was_offline": was_offline,
        }

    async def pause_device(
        self, device: NannyDevice, minutes: int | None, now: datetime | None = None
    ) -> NannyDevice:
        """minutes=None — выключить наблюдение бессрочно; иначе пауза на N минут."""
        now = now or now_msk()
        if minutes is None:
            device.monitoring_enabled = False
            device.paused_until = None
        else:
            device.monitoring_enabled = True
            device.paused_until = now + timedelta(minutes=int(minutes))
        await self.bump_config_version(device, now)
        return device

    async def resume_device(
        self, device: NannyDevice, now: datetime | None = None
    ) -> NannyDevice:
        device.monitoring_enabled = True
        device.paused_until = None
        await self.bump_config_version(device, now)
        return device

    # ---------- Конфиг ----------

    def get_effective_settings(self, device: NannyDevice) -> dict[str, Any]:
        settings = default_settings()
        stored = _loads(device.settings_json, {})
        for key, value in stored.items():
            settings[key] = value
        return settings

    async def build_config(self, device: NannyDevice) -> dict[str, Any]:
        rules = await self.repo.list_rules(device.id, only_enabled=True)
        return {
            "changed": True,
            "version": device.config_version,
            "server_time": now_msk().isoformat(),
            "monitoring_enabled": bool(device.monitoring_enabled),
            "paused_until": device.paused_until.isoformat()
            if device.paused_until
            else None,
            "settings": self.get_effective_settings(device),
            "rules": [self.rule_to_dict(rule) for rule in rules],
        }

    async def bump_config_version(
        self, device: NannyDevice, now: datetime | None = None
    ) -> int:
        """Инкрементирует версию конфига и просит агента перечитать его сразу."""
        now = now or now_msk()
        device.config_version += 1
        self.session.add(
            NannyCommand(
                device_id=device.id,
                type=COMMAND_RELOAD_CONFIG,
                payload_json="{}",
                status="pending",
                created_at=now,
            )
        )
        await self.session.commit()
        return device.config_version

    async def enqueue_command(
        self,
        device: NannyDevice,
        command_type: str,
        payload: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> NannyCommand:
        command = NannyCommand(
            device_id=device.id,
            type=command_type,
            payload_json=_dumps(payload or {}),
            status="pending",
            created_at=now or now_msk(),
        )
        self.session.add(command)
        await self.session.commit()
        await self.session.refresh(command)
        return command

    # ---------- Правила ----------

    @staticmethod
    def rule_to_dict(rule: NannyRule) -> dict[str, Any]:
        return {
            "id": rule.id,
            "device_id": rule.device_id,
            "name": rule.name,
            "enabled": bool(rule.enabled),
            "priority": rule.priority,
            "severity": rule.severity,
            "match": _loads(rule.match_json, {}),
            "schedule": _loads(rule.schedule_json, {}),
            "actions": _loads(rule.actions_json, {}),
            "created_at": rule.created_at.isoformat() if rule.created_at else None,
            "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
        }

    async def list_rules(self, device_id: int) -> list[NannyRule]:
        return await self.repo.list_rules(device_id)

    async def get_rule_for_device(
        self, device: NannyDevice, rule_id: int
    ) -> NannyRule:
        rule = await self.repo.get_rule(rule_id)
        if rule is None or rule.device_id != device.id:
            raise NannyNotFoundError("Правило не найдено")
        return rule

    async def create_rule(
        self, device: NannyDevice, data: dict[str, Any]
    ) -> NannyRule:
        now = now_msk()
        rule = NannyRule(
            device_id=device.id,
            name=data["name"],
            enabled=bool(data.get("enabled", True)),
            priority=int(data.get("priority", 100)),
            severity=data.get("severity", "warn"),
            match_json=_dumps(data.get("match") or {}),
            schedule_json=_dumps(data.get("schedule") or {}),
            actions_json=_dumps(data.get("actions") or {}),
            created_at=now,
            updated_at=now,
        )
        self.session.add(rule)
        await self.session.flush()
        await self.bump_config_version(device, now)
        await self.session.refresh(rule)
        return rule

    async def update_rule(
        self, device: NannyDevice, rule: NannyRule, data: dict[str, Any]
    ) -> NannyRule:
        for field in ("name", "enabled", "priority", "severity"):
            if field in data and data[field] is not None:
                setattr(rule, field, data[field])
        for field, column in (
            ("match", "match_json"),
            ("schedule", "schedule_json"),
            ("actions", "actions_json"),
        ):
            if field in data and data[field] is not None:
                setattr(rule, column, _dumps(data[field]))
        rule.updated_at = now_msk()
        await self.bump_config_version(device)
        return rule

    async def delete_rule(self, device: NannyDevice, rule: NannyRule) -> None:
        await self.session.delete(rule)
        await self.session.flush()
        await self.bump_config_version(device)

    # ---------- Команды ----------

    @staticmethod
    def command_to_dict(command: NannyCommand) -> dict[str, Any]:
        return {
            "id": command.id,
            "type": command.type,
            "payload": _loads(command.payload_json, {}),
            "status": command.status,
            "created_at": command.created_at.isoformat()
            if command.created_at
            else None,
        }

    async def take_pending_commands(
        self,
        device_id: int,
        after_id: int = 0,
        limit: int = 20,
        now: datetime | None = None,
    ) -> list[NannyCommand]:
        """Выдаёт агенту новые команды и помечает их доставленными."""
        now = now or now_msk()
        commands = await self.repo.list_pending_commands(
            device_id, after_id=after_id, limit=limit
        )
        if commands:
            for command in commands:
                command.status = "delivered"
                command.delivered_at = now
            await self.session.commit()
        return commands

    async def ack_command(
        self,
        device: NannyDevice,
        command_id: int,
        status: str,
        result: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> NannyCommand | None:
        command = await self.repo.get_command(command_id)
        if command is None or command.device_id != device.id:
            return None
        command.status = status
        command.done_at = now or now_msk()
        command.result_json = _dumps(result) if result is not None else None
        await self.session.commit()
        return command

    # ---------- События ----------

    async def record_event(
        self,
        device: NannyDevice,
        event_in: Any,
        now: datetime | None = None,
    ) -> tuple[NannyEvent, bool]:
        """
        Сохраняет событие идемпотентно по uid.
        Возвращает (событие, duplicate). event_in — pydantic-схема NannyEventIn.
        """
        existing = await self.repo.get_event_by_uid(event_in.uid)
        if existing is not None:
            if existing.device_id != device.id:
                raise NannyError("uid события принадлежит другому устройству")
            return existing, True

        ts = event_in.ts
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        ts_utc = ts.astimezone(timezone.utc).replace(tzinfo=None)
        ts_msk = ts.astimezone(MOSCOW_TZ).replace(tzinfo=None)

        rule: NannyRule | None = None
        if event_in.rule_id is not None:
            rule = await self.repo.get_rule(event_in.rule_id)
            if rule is not None and rule.device_id != device.id:
                rule = None

        event = NannyEvent(
            uid=event_in.uid,
            device_id=device.id,
            rule_id=rule.id if rule is not None else None,
            rule_name=rule.name if rule is not None else None,
            kind=event_in.kind,
            ts_utc=ts_utc,
            ts_msk=ts_msk,
            process=event_in.process,
            exe_path=event_in.exe_path,
            window_title=event_in.window_title,
            url=event_in.url,
            domain=event_in.domain,
            video_title=event_in.video_title,
            duration_s=event_in.duration_s,
            severity=event_in.severity
            or (
                "alert"
                if event_in.kind == "tamper"
                else (rule.severity if rule is not None else "info")
            ),
            # попытка обойти контроль (tamper) всегда уходит родителю
            notify=bool(event_in.notify or event_in.kind == "tamper"),
            notified=False,
            photo_sent=False,
            created_at=now or now_msk(),
        )
        try:
            self.session.add(event)
            await self.session.commit()
        except IntegrityError:
            # гонка двух одинаковых report — побеждает первый
            await self.session.rollback()
            existing = await self.repo.get_event_by_uid(event_in.uid)
            if existing is None:
                raise
            return existing, True
        await self.session.refresh(event)
        return event, False

    async def mark_event_delivery(
        self, event_id: int, notified: bool, photo_sent: bool
    ) -> None:
        await self.session.execute(
            update(NannyEvent)
            .where(NannyEvent.id == event_id)
            .values(notified=bool(notified), photo_sent=bool(photo_sent))
        )
        await self.session.commit()

    @staticmethod
    def event_to_dict(event: NannyEvent) -> dict[str, Any]:
        return {
            "id": event.id,
            "uid": event.uid,
            "rule_id": event.rule_id,
            "rule_name": event.rule_name,
            "kind": event.kind,
            "ts": event.ts_msk.isoformat() if event.ts_msk else None,
            "ts_utc": event.ts_utc.isoformat() if event.ts_utc else None,
            "process": event.process,
            "exe_path": event.exe_path,
            "window_title": event.window_title,
            "url": event.url,
            "domain": event.domain,
            "video_title": event.video_title,
            "duration_s": event.duration_s,
            "severity": event.severity,
            "notify": bool(event.notify),
            "notified": bool(event.notified),
            "photo_sent": bool(event.photo_sent),
        }

    async def list_events(
        self,
        device_id: int,
        *,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        rule_id: int | None = None,
        severity: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[NannyEvent], int]:
        items = await self.repo.list_events(
            device_id,
            date_from=date_from,
            date_to=date_to,
            rule_id=rule_id,
            severity=severity,
            limit=limit,
            offset=offset,
        )
        total = await self.repo.count_events(
            device_id,
            date_from=date_from,
            date_to=date_to,
            rule_id=rule_id,
            severity=severity,
        )
        return items, total

    # ---------- Оффлайн-контроль ----------

    async def collect_offline_alerts(
        self, now: datetime | None = None
    ) -> list[dict[str, Any]]:
        """
        Находит устройства, которые молчат дольше OFFLINE_ALERT_SECONDS в активном
        режиме наблюдения, помечает их и возвращает список для отправки алертов.
        """
        now = now or now_msk()
        devices = await self.repo.list_all_devices()
        alerts: list[dict[str, Any]] = []

        for device in devices:
            if self.is_paused(device, now):
                continue
            reference = device.last_seen_at or device.created_at
            if reference is None:
                continue
            silent_for = (now - reference).total_seconds()
            if silent_for < OFFLINE_ALERT_SECONDS:
                continue
            if device.offline_alerted_at is not None:
                since_alert = (now - device.offline_alerted_at).total_seconds()
                if since_alert < OFFLINE_ALERT_COOLDOWN_SECONDS:
                    continue
            device.offline_alerted_at = now
            alerts.append(
                {
                    "chat_id": device.owner_user_id,
                    "device_name": device.name,
                    "silent_minutes": int(silent_for // 60),
                    "last_seen_at": device.last_seen_at,
                }
            )
        if alerts:
            await self.session.commit()
        return alerts
