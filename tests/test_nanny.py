"""
Тесты StrictNanny (M1): сервис, нотификатор, watchdog и HTTP API.

Запуск из корня проекта:
    .venv/bin/python -m unittest discover -s tests -v
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("BOT_TOKEN", "123456:TEST_TOKEN")

import httpx
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import database.nanny_models  # noqa: F401
from database.models import Base, User
from database.nanny_models import NannyDevice
from services.nanny_notifier import (
    DeliveryJob,
    DeliveryResult,
    NannyNotifier,
    format_event_caption,
    format_offline_alert,
)
from services.nanny_service import (
    COMMAND_RELOAD_CONFIG,
    COMMAND_SCREENSHOT_NOW,
    NannyNotFoundError,
    NannyPairingError,
    NannyService,
)
from services.nanny_watchdog import run_watchdog_tick
from utils.time_utils import now_msk
from webapp.api.nanny_schemas import NannyEventIn

JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PARENT_ID = 1001


async def create_test_db(tmpdir: str):
    path = Path(tmpdir) / "nanny_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


def make_event_in(**overrides) -> NannyEventIn:
    data = {
        "uid": uuid.uuid4().hex,
        "ts": datetime(2026, 12, 21, 15, 42, 10, tzinfo=timezone.utc),
        "kind": "event",
        "process": "chrome.exe",
        "window_title": "Урок физики — YouTube - Google Chrome",
        "video_title": "Урок физики",
        "domain": "youtube.com",
        "duration_s": 42.5,
        "notify": True,
    }
    data.update(overrides)
    return NannyEventIn(**data)


class FakeSender:
    """Подмена Telegram-отправителя для тестов."""

    def __init__(self):
        self.messages: list[dict] = []
        self.photos: list[dict] = []
        self.fail_message = 0
        self.fail_photo = 0
        self.photo_api_error = False

    async def send_message(self, chat_id: int, text: str) -> None:
        if self.fail_message > 0:
            self.fail_message -= 1
            raise ConnectionError("network is down")
        self.messages.append({"chat_id": chat_id, "text": text})

    async def send_photo(self, chat_id: int, photo: bytes, caption: str) -> None:
        if self.fail_photo > 0:
            self.fail_photo -= 1
            if self.photo_api_error:
                raise TelegramBadRequest(
                    method=SendMessage(chat_id=chat_id, text="test"),
                    message="IMAGE_PROCESS_FAILED",
                )
            raise ConnectionError("network is down")
        self.photos.append({"chat_id": chat_id, "photo": photo, "caption": caption})


class _BaseNannyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="nanny_test_")
        self.engine, self.factory = await create_test_db(self.tmpdir)
        async with self.factory() as session:
            session.add(User(id=PARENT_ID, username="parent", is_boss=True))
            await session.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    async def _make_pairing(self) -> str:
        async with self.factory() as session:
            code, _ = await NannyService(session).create_pairing_code(PARENT_ID)
        return code

    async def _pair(self, code: str | None = None, **kwargs):
        code = code or await self._make_pairing()
        async with self.factory() as session:
            return await NannyService(session).pair_device(code, **kwargs)


class NannyServiceTests(_BaseNannyTest):
    async def test_pairing_flow_and_single_use_code(self):
        code = await self._make_pairing()
        self.assertEqual(len(code), 8)

        device, token = await self._pair(
            code, hostname="SON-PC", os="Windows 11", agent_version="0.1.0"
        )
        self.assertTrue(token.startswith("sn_"))
        self.assertEqual(device.name, "SON-PC")
        self.assertEqual(device.owner_user_id, PARENT_ID)
        self.assertEqual(device.status, "offline")
        self.assertNotEqual(device.token_hash, token)

        async with self.factory() as session:
            service = NannyService(session)
            authed = await service.authenticate_device(token)
            self.assertIsNotNone(authed)
            self.assertEqual(authed.id, device.id)
            self.assertIsNone(await service.authenticate_device("sn_wrong"))
            self.assertIsNone(await service.authenticate_device(token + "x"))

            # код одноразовый
            with self.assertRaises(NannyPairingError):
                await service.pair_device(code)
            # чужой код
            with self.assertRaises(NannyPairingError):
                await service.pair_device("WRONGCD1")

    async def test_pairing_code_expires_and_is_superseded(self):
        now = now_msk()
        async with self.factory() as session:
            service = NannyService(session)
            code1, _ = await service.create_pairing_code(PARENT_ID, now=now)
            code2, _ = await service.create_pairing_code(PARENT_ID, now=now)

            with self.assertRaises(NannyPairingError):
                await service.pair_device(code1, now=now)  # инвалидирован новым кодом
            with self.assertRaises(NannyPairingError):
                await service.pair_device(code2, now=now + timedelta(minutes=16))

            device, token = await service.pair_device(
                code2.lower(), now=now + timedelta(minutes=1)
            )
            self.assertTrue(token.startswith("sn_"))
            self.assertEqual(device.config_version, 1)

    async def test_rules_config_versions_and_commands(self):
        now = now_msk()
        async with self.factory() as session:
            service = NannyService(session)
            code, _ = await service.create_pairing_code(PARENT_ID, now=now)
            device, _ = await service.pair_device(code, hostname="SON-PC", now=now)

            self.assertEqual(device.config_version, 1)
            config = await service.build_config(device)
            self.assertEqual(config["version"], 1)
            self.assertEqual(config["rules"], [])
            self.assertEqual(config["settings"]["hotkey"], "ctrl+alt+shift+y")
            self.assertTrue(config["monitoring_enabled"])

            rule = await service.create_rule(
                device,
                {
                    "name": "YouTube — видео",
                    "enabled": True,
                    "priority": 100,
                    "severity": "warn",
                    "match": {"any_of": [{"url_host": ["youtube.com"]}]},
                    "schedule": {"days": [1, 2, 3, 4, 5]},
                    "actions": {"notify": ["telegram"], "cooldown_s": 60},
                },
            )
            self.assertEqual(device.config_version, 2)

            commands = await service.take_pending_commands(device.id)
            self.assertEqual([c.type for c in commands], [COMMAND_RELOAD_CONFIG])
            self.assertEqual(commands[0].status, "delivered")
            # повторно не выдаются
            self.assertEqual(await service.take_pending_commands(device.id), [])
            acked = await service.ack_command(
                device, commands[0].id, "done", {"version": 2}
            )
            self.assertEqual(acked.status, "done")

            config = await service.build_config(device)
            self.assertEqual(config["version"], 2)
            self.assertEqual(len(config["rules"]), 1)
            self.assertEqual(config["rules"][0]["id"], rule.id)
            self.assertEqual(
                config["rules"][0]["match"], {"any_of": [{"url_host": ["youtube.com"]}]}
            )
            self.assertEqual(config["rules"][0]["actions"]["cooldown_s"], 60)

            # heartbeat: версия совпала/не совпала
            hb = await service.heartbeat(
                device, status="watching", client_config_version=2
            )
            self.assertFalse(hb["config_changed"])
            self.assertEqual(hb["config_version"], 2)
            hb = await service.heartbeat(
                device, status="watching", client_config_version=1
            )
            self.assertTrue(hb["config_changed"])
            self.assertEqual(device.status, "watching")

            # обновление и удаление правила двигают версию
            await service.update_rule(device, rule, {"enabled": False})
            self.assertEqual(device.config_version, 3)
            self.assertFalse(rule.enabled)
            await service.delete_rule(device, rule)
            self.assertEqual(device.config_version, 4)
            config = await service.build_config(device)
            self.assertEqual(config["rules"], [])

    async def test_pause_and_resume(self):
        device, _ = await self._pair()
        now = now_msk()
        async with self.factory() as session:
            service = NannyService(session)
            device = await session.get(NannyDevice, device.id)
            self.assertFalse(service.is_paused(device, now))

            await service.pause_device(device, 30, now=now)
            self.assertEqual(device.paused_until, now + timedelta(minutes=30))
            self.assertTrue(service.is_paused(device, now + timedelta(minutes=1)))
            self.assertFalse(service.is_paused(device, now + timedelta(minutes=31)))

            await service.resume_device(device, now=now)
            self.assertTrue(device.monitoring_enabled)
            self.assertIsNone(device.paused_until)
            self.assertFalse(service.is_paused(device, now))

            await service.pause_device(device, None, now=now)
            self.assertFalse(device.monitoring_enabled)
            self.assertTrue(service.is_paused(device, now + timedelta(days=365)))

    async def test_record_event_dedupe_timezone_and_rule_snapshot(self):
        device, _ = await self._pair()
        async with self.factory() as session:
            service = NannyService(session)
            rule = await service.create_rule(
                device,
                {"name": "YouTube", "severity": "warn", "match": {"process": ["chrome.exe"]}},
            )
            event_in = make_event_in(rule_id=rule.id, severity=None)
            event, duplicate = await service.record_event(device, event_in)
            self.assertFalse(duplicate)
            self.assertTrue(event.notify)
            self.assertFalse(event.notified)
            self.assertEqual(event.rule_id, rule.id)
            self.assertEqual(event.rule_name, "YouTube")
            self.assertEqual(event.severity, "warn")
            # 15:42 UTC == 18:42 МСК
            self.assertEqual(event.ts_utc, datetime(2026, 12, 21, 15, 42, 10))
            self.assertEqual(event.ts_msk, datetime(2026, 12, 21, 18, 42, 10))

            again, duplicate = await service.record_event(device, event_in)
            self.assertTrue(duplicate)
            self.assertEqual(again.id, event.id)

            tamper = await service.record_event(
                device, make_event_in(kind="tamper", rule_id=None, notify=True)
            )
            tamper_event, tamper_dup = tamper
            self.assertFalse(tamper_dup)
            self.assertIsNone(tamper_event.rule_id)
            self.assertEqual(tamper_event.severity, "alert")
            self.assertTrue(tamper_event.notify)

            silent_tamper, _ = await service.record_event(
                device, make_event_in(kind="tamper", rule_id=None, notify=False)
            )
            self.assertEqual(silent_tamper.severity, "alert")
            self.assertTrue(silent_tamper.notify)

    async def test_offline_alerts_and_online_recovery(self):
        device, _ = await self._pair()
        now = now_msk()
        async with self.factory() as session:
            service = NannyService(session)
            db_device = await session.get(NannyDevice, device.id)
            db_device.last_seen_at = now - timedelta(minutes=10)
            db_device.created_at = now - timedelta(minutes=10)
            await session.commit()

            alerts = await service.collect_offline_alerts(now)
            self.assertEqual(len(alerts), 1)
            self.assertEqual(alerts[0]["chat_id"], PARENT_ID)
            self.assertEqual(alerts[0]["device_name"], device.name)
            self.assertEqual(alerts[0]["silent_minutes"], 10)

            # повторно не алертим
            self.assertEqual(await service.collect_offline_alerts(now), [])

            # агент вернулся — узнаём, что он был оффлайн
            hb = await service.heartbeat(db_device, status="watching")
            self.assertTrue(hb["was_offline"])
            self.assertIsNone(db_device.offline_alerted_at)
            hb = await service.heartbeat(db_device, status="watching")
            self.assertFalse(hb["was_offline"])

            # на паузе алертов нет
            await service.pause_device(db_device, None, now=now)
            db_device.last_seen_at = now - timedelta(hours=1)
            await session.commit()
            self.assertEqual(await service.collect_offline_alerts(now), [])


    async def test_settings_update_and_delete_device_cascade(self):
        device, token = await self._pair(hostname="SON-PC")
        now = now_msk()
        async with self.factory() as session:
            service = NannyService(session)
            db_device = await session.get(NannyDevice, device.id)
            self.assertEqual(
                service.get_effective_settings(db_device),
                {
                    "hotkey": "ctrl+alt+shift+y",
                    "heartbeat_s": 30,
                    "command_poll_s": 25,
                    "config_poll_s": 20,
                    "idle_s": 300,
                    "observe_interval_s": 1.0,
                    "screenshot": {
                        "mode": "window_monitor",
                        "max_width": 1280,
                        "quality": 70,
                    },
                },
            )

            settings = await service.update_device_settings(
                db_device,
                {
                    "hotkey": "ctrl+alt+shift+y",
                    "heartbeat_s": 45,
                    "screenshot": {"quality": 85, "mode": "primary_monitor"},
                },
                now=now,
            )
            self.assertEqual(settings["heartbeat_s"], 45)
            self.assertEqual(settings["screenshot"]["quality"], 85)
            self.assertEqual(settings["screenshot"]["mode"], "primary_monitor")
            self.assertEqual(settings["screenshot"]["max_width"], 1280)
            self.assertEqual(db_device.config_version, 2)
            commands = await service.take_pending_commands(db_device.id, now=now)
            self.assertEqual([c.type for c in commands], [COMMAND_RELOAD_CONFIG])

            # повтор с теми же значениями не двигает версию
            await service.update_device_settings(
                db_device, {"heartbeat_s": 45}, now=now
            )
            self.assertEqual(db_device.config_version, 2)

            rule = await service.create_rule(
                db_device, {"name": "Правило", "match": {"process": ["chrome.exe"]}}
            )
            await service.record_event(db_device, make_event_in(rule_id=rule.id))
            await service.enqueue_command(db_device, COMMAND_SCREENSHOT_NOW)
            unused_code, _ = await service.create_pairing_code(PARENT_ID, now=now)
            self.assertEqual(db_device.config_version, 3)

            await service.delete_device(db_device, PARENT_ID)
            self.assertIsNone(await session.get(NannyDevice, device.id))
            self.assertIsNone(await session.get(type(rule), rule.id))
            self.assertIsNone(await service.repo.get_pairing_by_code(unused_code))
            self.assertIsNone(await service.authenticate_device(token))
            self.assertEqual(await service.list_rules(device.id), [])
            self.assertEqual(await service.repo.list_events(device.id), [])
            self.assertEqual(await service.repo.count_pending_commands(device.id), 0)

            # чужой владелец не может удалить устройство
            with self.assertRaises(NannyNotFoundError):
                await service.delete_device(db_device, 999)

    async def test_command_redelivery_without_ack_respects_after_id(self):
        device, _ = await self._pair()
        now = now_msk()
        async with self.factory() as session:
            service = NannyService(session)
            device = await session.get(NannyDevice, device.id)
            command = await service.enqueue_command(
                device, COMMAND_SCREENSHOT_NOW, now=now
            )
            first = await service.take_pending_commands(device.id, now=now)
            self.assertEqual([c.id for c in first], [command.id])
            self.assertEqual(first[0].status, "delivered")

            # без ack до истечения порога повторно не выдаётся
            self.assertEqual(
                await service.take_pending_commands(
                    device.id, now=now + timedelta(seconds=119)
                ),
                [],
            )
            # после порога и с курсором < id — переотдаётся
            second = await service.take_pending_commands(
                device.id, after_id=0, now=now + timedelta(seconds=121)
            )
            self.assertEqual([c.id for c in second], [command.id])
            self.assertEqual(second[0].status, "delivered")
            # если агент уже сдвинул курсор past command.id — не переотдаём
            self.assertEqual(
                await service.take_pending_commands(
                    device.id,
                    after_id=command.id,
                    now=now + timedelta(seconds=500),
                ),
                [],
            )
            # после ack команда тоже не переотдаётся
            await service.ack_command(device, command.id, "done", {"ok": True})
            self.assertEqual(
                await service.take_pending_commands(
                    device.id, after_id=0, now=now + timedelta(seconds=500)
                ),
                [],
            )

    async def test_heartbeat_clock_skew_creates_tamper_with_cooldown(self):
        device, _ = await self._pair()
        now = now_msk()
        async with self.factory() as session:
            service = NannyService(session)
            device = await session.get(NannyDevice, device.id)
            hb = await service.heartbeat(
                device, status="watching", clock_skew_s=600, now=now
            )
            event = hb["clock_skew_event"]
            self.assertIsNotNone(event)
            self.assertEqual(event.kind, "tamper")
            self.assertEqual(event.process, "clock_skew")
            self.assertEqual(event.severity, "alert")
            self.assertTrue(event.notify)
            self.assertEqual(event.duration_s, 600)
            self.assertIn("Дрейф часов", event.window_title)

            # в пределах cooldown новое событие не создаётся
            hb = await service.heartbeat(
                device,
                status="watching",
                clock_skew_s=-400,
                now=now + timedelta(minutes=5),
            )
            self.assertIsNone(hb["clock_skew_event"])
            # малый дрейф тоже игнорируется
            hb = await service.heartbeat(
                device,
                status="watching",
                clock_skew_s=120,
                now=now + timedelta(hours=1),
            )
            self.assertIsNone(hb["clock_skew_event"])
            # после cooldown — снова событие
            hb = await service.heartbeat(
                device,
                status="watching",
                clock_skew_s=900,
                now=now + timedelta(minutes=31),
            )
            self.assertIsNotNone(hb["clock_skew_event"])


class NannyNotifierTests(_BaseNannyTest):
    async def _make_notifier(self, sender: FakeSender, **kwargs) -> NannyNotifier:
        kwargs.setdefault("min_interval_s", 0.0)
        kwargs.setdefault("retry_delay_s", 0.01)
        return NannyNotifier(sender, self.factory, **kwargs)

    async def _submit(self, notifier, job: DeliveryJob, timeout=3.0) -> DeliveryResult:
        future = notifier.submit(job)
        return await asyncio.wait_for(future, timeout=timeout)

    async def _record_event(self, notify=True):
        device, _ = await self._pair()
        async with self.factory() as session:
            event, _ = await NannyService(session).record_event(
                device, make_event_in(notify=notify)
            )
        return device, event

    async def test_photo_delivered_and_flags_persisted(self):
        sender = FakeSender()
        notifier = await self._make_notifier(sender)
        try:
            device, event = await self._record_event()
            result = await self._submit(
                notifier,
                DeliveryJob(
                    chat_id=PARENT_ID,
                    text=format_event_caption(device.name, event),
                    photo=JPEG_BYTES,
                    event_id=event.id,
                ),
            )
            self.assertTrue(result.notified)
            self.assertTrue(result.photo_sent)
            self.assertEqual(len(sender.photos), 1)
            self.assertEqual(sender.photos[0]["photo"], JPEG_BYTES)
            self.assertEqual(sender.photos[0]["chat_id"], PARENT_ID)
            self.assertIn("YouTube", sender.photos[0]["caption"])

            async with self.factory() as session:
                fresh = await NannyService(session).repo.get_event(event.id)
                self.assertTrue(fresh.notified)
                self.assertTrue(fresh.photo_sent)
        finally:
            await notifier.close()

    async def test_photo_api_error_falls_back_to_text(self):
        sender = FakeSender()
        sender.fail_photo = 1
        sender.photo_api_error = True
        notifier = await self._make_notifier(sender)
        try:
            device, event = await self._record_event()
            result = await self._submit(
                notifier,
                DeliveryJob(
                    chat_id=PARENT_ID,
                    text="caption",
                    photo=JPEG_BYTES,
                    event_id=event.id,
                ),
            )
            self.assertTrue(result.notified)
            self.assertFalse(result.photo_sent)
            self.assertEqual(sender.photos, [])
            self.assertEqual(len(sender.messages), 1)
            async with self.factory() as session:
                fresh = await NannyService(session).repo.get_event(event.id)
                self.assertTrue(fresh.notified)
                self.assertFalse(fresh.photo_sent)
        finally:
            await notifier.close()

    async def test_network_errors_retried_then_success(self):
        sender = FakeSender()
        sender.fail_message = 2  # упадёт два раза, с третьей попытки ок
        notifier = await self._make_notifier(sender, max_attempts=3)
        try:
            _, event = await self._record_event()
            result = await self._submit(
                notifier,
                DeliveryJob(chat_id=PARENT_ID, text="hi", event_id=event.id),
            )
            self.assertTrue(result.notified)
            self.assertEqual(len(sender.messages), 1)
        finally:
            await notifier.close()

    async def test_all_attempts_failed_marks_not_notified(self):
        sender = FakeSender()
        sender.fail_message = 10
        notifier = await self._make_notifier(sender, max_attempts=2)
        try:
            _, event = await self._record_event()
            result = await self._submit(
                notifier,
                DeliveryJob(chat_id=PARENT_ID, text="hi", event_id=event.id),
            )
            self.assertFalse(result.notified)
            self.assertFalse(result.photo_sent)
            async with self.factory() as session:
                fresh = await NannyService(session).repo.get_event(event.id)
                self.assertFalse(fresh.notified)
        finally:
            await notifier.close()

    async def test_messages_per_chat_are_serialized(self):
        sender = FakeSender()
        notifier = await self._make_notifier(sender, min_interval_s=0.05)
        try:
            start = time.monotonic()
            futures = [
                notifier.submit(DeliveryJob(chat_id=PARENT_ID, text=f"m{i}"))
                for i in range(3)
            ]
            await asyncio.wait_for(asyncio.gather(*futures), timeout=3.0)
            elapsed = time.monotonic() - start
            self.assertEqual([m["text"] for m in sender.messages], ["m0", "m1", "m2"])
            self.assertGreaterEqual(elapsed, 0.09)
        finally:
            await notifier.close()

    async def test_watchdog_sends_offline_alert(self):
        sender = FakeSender()
        notifier = await self._make_notifier(sender)
        try:
            device, _ = await self._pair()
            now = now_msk()
            async with self.factory() as session:
                db_device = await session.get(NannyDevice, device.id)
                db_device.last_seen_at = now - timedelta(minutes=10)
                db_device.created_at = now - timedelta(minutes=10)
                await session.commit()

            sent = await run_watchdog_tick(
                notifier, now=now, session_factory=self.factory
            )
            self.assertEqual(sent, 1)

            for _ in range(100):
                if sender.messages:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(len(sender.messages), 1)
            self.assertEqual(sender.messages[0]["chat_id"], PARENT_ID)
            self.assertIn("не на связи", sender.messages[0]["text"])

            # повторный тик не спамит
            self.assertEqual(
                await run_watchdog_tick(notifier, now=now, session_factory=self.factory),
                0,
            )
        finally:
            await notifier.close()


class NannyFormattingTests(unittest.TestCase):
    def test_caption_escapes_html_and_truncates(self):
        class Event:
            rule_name = "YouTube <b>"
            kind = "event"
            severity = "warn"
            process = "chrome.exe"
            window_title = "A & B " + "x" * 2000
            video_title = None
            domain = "youtube.com"
            url = None
            duration_s = 3725
            ts_msk = datetime(2026, 12, 21, 18, 42, 10)

        caption = format_event_caption("ПК <учащегося>", Event())
        self.assertIn("&lt;b&gt;", caption)
        self.assertIn("ПК &lt;учащегося&gt;", caption)
        self.assertIn("A &amp; B", caption)
        self.assertIn("1 ч 02 мин", caption)
        self.assertLessEqual(len(caption), 1024)

    def test_offline_alert_escapes_device_name(self):
        text = format_offline_alert("<script>", 7)
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("7 мин", text)


class NannyApiTests(_BaseNannyTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from database.database import get_db_session
        from webapp.api.auth import get_current_user
        from webapp.main import app

        self.app = app
        self.parent = User(id=PARENT_ID, username="parent", is_boss=True)
        self.employee = User(id=2002, username="employee", is_boss=False)
        self.current_user = self.parent
        self.sender = FakeSender()

        async def override_db():
            async with self.factory() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        def override_user():
            return self.current_user

        self.app.dependency_overrides[get_db_session] = override_db
        self.app.dependency_overrides[get_current_user] = override_user
        self.notifier = NannyNotifier(
            self.sender, self.factory, min_interval_s=0.0, retry_delay_s=0.0
        )
        self.app.state.nanny_notifier = self.notifier
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.notifier.close()
        self.app.state.nanny_notifier = None
        from database.database import get_db_session
        from webapp.api.auth import get_current_user

        self.app.dependency_overrides.pop(get_db_session, None)
        self.app.dependency_overrides.pop(get_current_user, None)
        await super().asyncTearDown()

    async def _pair_via_api(self):
        code = await self._make_pairing()
        response = await self.client.post(
            "/api/nanny/agent/pair",
            json={"code": code.lower(), "hostname": "SON-PC", "os": "Windows 11"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        return payload["device_id"], payload["device_token"]

    async def _report(self, token, event: dict, screenshot: bytes | None = None):
        headers = {"Authorization": f"Bearer {token}"}
        data = {"event": json.dumps(event, ensure_ascii=False)}
        if screenshot is None:
            return await self.client.post(
                "/api/nanny/agent/report", headers=headers, data=data
            )
        return await self.client.post(
            "/api/nanny/agent/report",
            headers=headers,
            data=data,
            files={"screenshot": ("screen.jpg", screenshot, "image/jpeg")},
        )

    # ---------- Агент API ----------

    async def test_agent_auth_and_pair_errors(self):
        response = await self.client.post(
            "/api/nanny/agent/pair", json={"code": "BADCODE1"}
        )
        self.assertEqual(response.status_code, 400)

        device_id, token = await self._pair_via_api()
        self.assertIsInstance(device_id, int)
        self.assertTrue(token.startswith("sn_"))

        # без токена и с чужим токеном
        self.assertEqual(
            (await self.client.post("/api/nanny/agent/heartbeat", json={})).status_code,
            401,
        )
        self.assertEqual(
            (
                await self.client.post(
                    "/api/nanny/agent/heartbeat",
                    json={},
                    headers={"Authorization": "Bearer sn_wrong"},
                )
            ).status_code,
            401,
        )

        headers = {"Authorization": f"Bearer {token}"}
        response = await self.client.post(
            "/api/nanny/agent/heartbeat",
            json={
                "status": "watching",
                "current_window": "YouTube - Google Chrome",
                "current_process": "chrome.exe",
                "agent_version": "0.1.0",
                "config_version": 0,
            },
            headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        hb = response.json()
        self.assertTrue(hb["config_changed"])
        self.assertEqual(hb["config_version"], 1)
        self.assertEqual(hb["pending_commands"], 0)

        response = await self.client.get(
            "/api/nanny/agent/config", params={"version": 1}, headers=headers
        )
        self.assertFalse(response.json()["changed"])

        response = await self.client.get(
            "/api/nanny/agent/config", params={"version": 0}, headers=headers
        )
        config = response.json()
        self.assertTrue(config["changed"])
        self.assertEqual(config["settings"]["hotkey"], "ctrl+alt+shift+y")
        self.assertEqual(config["rules"], [])

    async def test_report_saves_event_and_sends_photo_once(self):
        device_id, token = await self._pair_via_api()
        uid = uuid.uuid4().hex
        event = {
            "uid": uid,
            "ts": "2026-12-21T15:42:10+00:00",
            "kind": "event",
            "process": "chrome.exe",
            "window_title": "Урок — YouTube - Google Chrome",
            "video_title": "Урок физики",
            "domain": "youtube.com",
            "duration_s": 12.5,
            "notify": True,
        }

        response = await self._report(token, event, screenshot=JPEG_BYTES)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertFalse(payload["duplicate"])
        self.assertTrue(payload["notified"])
        self.assertTrue(payload["photo_sent"])
        self.assertEqual(len(self.sender.photos), 1)
        self.assertEqual(self.sender.photos[0]["photo"], JPEG_BYTES)
        self.assertEqual(self.sender.messages, [])

        # повтор того же uid — без второго сообщения
        response = await self._report(token, event, screenshot=JPEG_BYTES)
        payload = response.json()
        self.assertTrue(payload["duplicate"])
        self.assertTrue(payload["notified"])
        self.assertEqual(len(self.sender.photos), 1)

    async def test_report_retries_delivery_after_failure(self):
        _, token = await self._pair_via_api()
        self.sender.fail_message = 100
        self.notifier._max_attempts = 1
        uid = uuid.uuid4().hex
        event = {"uid": uid, "ts": "2026-12-21T15:42:10Z", "kind": "event"}

        response = await self._report(token, event)
        payload = response.json()
        self.assertFalse(payload["duplicate"])
        self.assertFalse(payload["notified"])

        # Telegram «починился», агент повторяет тот же uid уже со скриншотом
        self.sender.fail_message = 0
        response = await self._report(token, event, screenshot=JPEG_BYTES)
        payload = response.json()
        self.assertTrue(payload["duplicate"])
        self.assertTrue(payload["notified"])
        self.assertTrue(payload["photo_sent"])
        self.assertEqual(len(self.sender.photos), 1)

    async def test_report_notify_false_and_bad_screenshot(self):
        _, token = await self._pair_via_api()
        event = {
            "uid": uuid.uuid4().hex,
            "ts": "2026-12-21T15:42:10Z",
            "kind": "event",
            "notify": False,
        }
        response = await self._report(token, event, screenshot=JPEG_BYTES)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertFalse(payload["notified"])
        self.assertFalse(payload["photo_sent"])
        self.assertEqual(self.sender.photos, [])
        self.assertEqual(self.sender.messages, [])

        response = await self._report(
            token,
            {"uid": uuid.uuid4().hex, "ts": "2026-12-21T15:42:10Z", "kind": "event"},
            screenshot=b"not an image",
        )
        self.assertEqual(response.status_code, 400)

        response = await self.client.post(
            "/api/nanny/agent/report",
            headers={"Authorization": f"Bearer {token}"},
            data={"event": "{not json"},
        )
        self.assertEqual(response.status_code, 422)

    async def test_commands_long_poll_and_ack(self):
        device_id, token = await self._pair_via_api()
        headers = {"Authorization": f"Bearer {token}"}

        async def enqueue_later():
            await asyncio.sleep(0.3)
            async with self.factory() as session:
                device = await session.get(NannyDevice, device_id)
                await NannyService(session).enqueue_command(
                    device, COMMAND_SCREENSHOT_NOW
                )

        task = asyncio.create_task(enqueue_later())
        response = await self.client.get(
            "/api/nanny/agent/commands",
            params={"after_id": 0, "wait": 3.0},
            headers=headers,
        )
        await task
        self.assertEqual(response.status_code, 200, response.text)
        commands = response.json()["commands"]
        self.assertEqual([c["type"] for c in commands], [COMMAND_SCREENSHOT_NOW])
        command_id = commands[0]["id"]

        response = await self.client.post(
            f"/api/nanny/agent/commands/{command_id}/ack",
            headers=headers,
            json={"status": "done", "result": {"ok": True}},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["command_status"], "done")

        response = await self.client.get(
            "/api/nanny/agent/commands",
            params={"after_id": command_id, "wait": 0},
            headers=headers,
        )
        self.assertEqual(response.json()["commands"], [])

    # ---------- Родительский API ----------

    async def test_admin_devices_pause_resume_screenshot(self):
        device_id, _ = await self._pair_via_api()

        response = await self.client.get("/api/nanny/admin/devices")
        devices = response.json()["devices"]
        self.assertEqual(len(devices), 1)
        self.assertFalse(devices[0]["online"])
        self.assertFalse(devices[0]["paused"])

        response = await self.client.post(
            f"/api/nanny/admin/devices/{device_id}/pause", json={"minutes": 30}
        )
        self.assertTrue(response.json()["device"]["paused"])
        self.assertEqual(response.json()["device"]["config_version"], 2)

        response = await self.client.post(
            f"/api/nanny/admin/devices/{device_id}/resume"
        )
        self.assertFalse(response.json()["device"]["paused"])
        self.assertEqual(response.json()["device"]["config_version"], 3)

        response = await self.client.post(
            f"/api/nanny/admin/devices/{device_id}/pause", json={}
        )
        self.assertFalse(response.json()["device"]["monitoring_enabled"])

        response = await self.client.post(
            f"/api/nanny/admin/devices/{device_id}/screenshot"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("command_id", response.json())

        response = await self.client.get("/api/nanny/admin/devices/9999")
        self.assertEqual(response.status_code, 404)

    async def test_admin_rules_crud_validation_and_config_push(self):
        device_id, token = await self._pair_via_api()
        rule_body = {
            "name": "YouTube — видео",
            "severity": "warn",
            "match": {"any_of": [{"url_host": ["youtube.com"]}]},
            "schedule": {"days": [1, 2, 3, 4, 5], "windows": [{"start": "08:00", "end": "14:00"}]},
            "actions": {"notify": ["telegram"], "cooldown_s": 60},
        }
        response = await self.client.post(
            f"/api/nanny/admin/devices/{device_id}/rules", json=rule_body
        )
        self.assertEqual(response.status_code, 200, response.text)
        rule_id = response.json()["rule"]["id"]

        # некорректные правила отклоняются
        bad_match = {**rule_body, "match": {"proc": ["chrome.exe"]}}
        self.assertEqual(
            (
                await self.client.post(
                    f"/api/nanny/admin/devices/{device_id}/rules", json=bad_match
                )
            ).status_code,
            422,
        )
        bad_regex = {**rule_body, "match": {"window_title_re": "("}}
        self.assertEqual(
            (
                await self.client.post(
                    f"/api/nanny/admin/devices/{device_id}/rules", json=bad_regex
                )
            ).status_code,
            422,
        )
        bad_schedule = {**rule_body, "schedule": {"days": [0, 8]}}
        self.assertEqual(
            (
                await self.client.post(
                    f"/api/nanny/admin/devices/{device_id}/rules", json=bad_schedule
                )
            ).status_code,
            422,
        )

        # агент получает правило в конфиге
        response = await self.client.get(
            "/api/nanny/agent/config",
            params={"version": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        config = response.json()
        self.assertEqual(config["version"], 2)
        self.assertEqual(len(config["rules"]), 1)
        self.assertEqual(config["rules"][0]["name"], "YouTube — видео")

        response = await self.client.put(
            f"/api/nanny/admin/devices/{device_id}/rules/{rule_id}",
            json={"enabled": False},
        )
        self.assertFalse(response.json()["rule"]["enabled"])
        self.assertEqual(response.json()["rule"]["name"], "YouTube — видео")

        # выключенное правило не попадает в конфиг
        response = await self.client.get(
            "/api/nanny/agent/config",
            params={"version": 0},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(response.json()["rules"], [])

        response = await self.client.delete(
            f"/api/nanny/admin/devices/{device_id}/rules/{rule_id}"
        )
        self.assertEqual(response.status_code, 200)
        response = await self.client.get(
            f"/api/nanny/admin/devices/{device_id}/rules"
        )
        self.assertEqual(response.json()["rules"], [])

    async def test_admin_events_journal(self):
        device_id, token = await self._pair_via_api()
        for kind, severity in (("event", "warn"), ("tamper", "alert")):
            event = {
                "uid": uuid.uuid4().hex,
                "ts": "2026-12-21T15:42:10Z",
                "kind": kind,
                "process": "chrome.exe",
                "severity": severity,
                "notify": False,
            }
            self.assertEqual((await self._report(token, event)).status_code, 200)

        response = await self.client.get(
            f"/api/nanny/admin/devices/{device_id}/events",
            params={"date": "2026-12-21"},
        )
        payload = response.json()
        self.assertEqual(payload["total"], 2)
        self.assertEqual(len(payload["events"]), 2)
        self.assertEqual(payload["events"][0]["kind"], "tamper")

        response = await self.client.get(
            f"/api/nanny/admin/devices/{device_id}/events",
            params={"date": "2026-12-22"},
        )
        self.assertEqual(response.json()["total"], 0)

        response = await self.client.get(
            f"/api/nanny/admin/devices/{device_id}/events",
            params={"severity": "warn"},
        )
        self.assertEqual(response.json()["total"], 1)
        self.assertEqual(response.json()["events"][0]["kind"], "event")

        response = await self.client.get(
            f"/api/nanny/admin/devices/{device_id}/events",
            params={"date": "21.12.2026"},
        )
        self.assertEqual(response.status_code, 400)

    async def test_admin_pairing_code_endpoint(self):
        from bot.config import config as bot_config
        from services.nanny_pairing import decode_pairing_key, normalize_server_url

        response = await self.client.post("/api/nanny/admin/pairing-code")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(len(payload["code"]), 8)
        self.assertEqual(payload["ttl_minutes"], 15)
        expected_url = normalize_server_url(bot_config.webapp_url)
        self.assertEqual(payload["server_url"], expected_url)
        self.assertTrue(payload["key"].startswith("SN1."))
        decoded = decode_pairing_key(payload["key"])
        self.assertEqual(decoded.code, payload["code"])
        self.assertEqual(decoded.url, expected_url)

    async def test_admin_settings_report_delete_and_restart(self):
        device_id, token = await self._pair_via_api()
        headers = {"Authorization": f"Bearer {token}"}

        response = await self.client.get(
            f"/api/nanny/admin/devices/{device_id}/settings"
        )
        self.assertEqual(response.status_code, 200, response.text)
        settings = response.json()["settings"]
        self.assertEqual(settings["hotkey"], "ctrl+alt+shift+y")
        self.assertEqual(settings["screenshot"]["mode"], "window_monitor")

        response = await self.client.put(
            f"/api/nanny/admin/devices/{device_id}/settings",
            json={
                "hotkey": "Shift+Ctrl+Y",
                "heartbeat_s": 45,
                "screenshot": {"quality": 85, "mode": "primary_monitor"},
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["settings"]["hotkey"], "ctrl+shift+y")
        self.assertEqual(payload["settings"]["heartbeat_s"], 45)
        self.assertEqual(payload["settings"]["screenshot"]["quality"], 85)
        self.assertEqual(payload["device"]["config_version"], 2)

        response = await self.client.get(
            "/api/nanny/agent/config", params={"version": 0}, headers=headers
        )
        config = response.json()
        self.assertEqual(config["settings"]["hotkey"], "ctrl+shift+y")
        self.assertEqual(config["settings"]["screenshot"]["mode"], "primary_monitor")
        commands = await self.client.get(
            "/api/nanny/agent/commands",
            params={"after_id": 0, "wait": 0},
            headers=headers,
        )
        self.assertEqual([c["type"] for c in commands.json()["commands"]], ["reload_config"])

        # некорректный хоткей / качество — 422
        self.assertEqual(
            (
                await self.client.put(
                    f"/api/nanny/admin/devices/{device_id}/settings",
                    json={"hotkey": "y"},
                )
            ).status_code,
            422,
        )
        self.assertEqual(
            (
                await self.client.put(
                    f"/api/nanny/admin/devices/{device_id}/settings",
                    json={"screenshot": {"quality": 5}},
                )
            ).status_code,
            422,
        )

        response = await self.client.post(
            f"/api/nanny/admin/devices/{device_id}/restart-agent"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("command_id", response.json())

        # события за два дня и отчёт за один
        for day, kind, severity in (
            ("2026-12-21", "event", "warn"),
            ("2026-12-21", "tamper", "alert"),
            ("2026-12-22", "event", "info"),
        ):
            event = {
                "uid": uuid.uuid4().hex,
                "ts": f"{day}T15:42:10Z",
                "kind": kind,
                "process": "chrome.exe",
                "domain": "youtube.com",
                "video_title": "Урок",
                "duration_s": 30,
                "severity": severity,
                "notify": False,
            }
            self.assertEqual((await self._report(token, event)).status_code, 200)

        response = await self.client.get(
            f"/api/nanny/admin/devices/{device_id}/report",
            params={"date": "2026-12-21"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()["report"]
        self.assertEqual(report["date"], "2026-12-21")
        self.assertEqual(report["total_events"], 2)
        self.assertEqual(report["tamper_count"], 1)
        self.assertEqual(report["severity_counts"], {"info": 0, "warn": 1, "alert": 1})
        self.assertEqual(report["processes"][0], {"name": "chrome.exe", "count": 2})
        self.assertEqual(report["domains"][0], {"name": "youtube.com", "count": 2})
        self.assertEqual(report["videos"][0], {"name": "Урок", "count": 2})
        self.assertEqual(sum(rule["count"] for rule in report["rules"]), 2)
        self.assertEqual(sum(rule["duration_s"] for rule in report["rules"]), 60)

        response = await self.client.get(
            f"/api/nanny/admin/devices/{device_id}/report",
            params={"date": "21.12.2026"},
        )
        self.assertEqual(response.status_code, 400)

        # DELETE отвязывает устройство и убивает токен агента
        response = await self.client.delete(
            f"/api/nanny/admin/devices/{device_id}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            (
                await self.client.get(
                    "/api/nanny/admin/devices", params={}
                )
            ).json()["devices"],
            [],
        )
        self.assertEqual(
            (
                await self.client.post(
                    "/api/nanny/agent/heartbeat", json={}, headers=headers
                )
            ).status_code,
            401,
        )
        self.assertEqual(
            (
                await self.client.get(
                    f"/api/nanny/admin/devices/{device_id}"
                )
            ).status_code,
            404,
        )

    async def test_heartbeat_clock_skew_returns_event_and_notifies(self):
        device_id, token = await self._pair_via_api()
        headers = {"Authorization": f"Bearer {token}"}
        response = await self.client.post(
            "/api/nanny/agent/heartbeat",
            json={"status": "watching", "clock_skew_s": 600},
            headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertIsInstance(payload["clock_skew_event_id"], int)

        for _ in range(100):
            if self.sender.messages:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertEqual(self.sender.messages[0]["chat_id"], PARENT_ID)
        self.assertIn("Проверка защиты", self.sender.messages[0]["text"])
        self.assertIn("Дрейф часов", self.sender.messages[0]["text"])

        # повтор в пределах cooldown не создаёт новое событие
        response = await self.client.post(
            "/api/nanny/agent/heartbeat",
            json={"status": "watching", "clock_skew_s": -600},
            headers=headers,
        )
        self.assertIsNone(response.json()["clock_skew_event_id"])

        async with self.factory() as session:
            events, total = await NannyService(session).list_events(device_id)
        self.assertEqual(total, 1)
        self.assertEqual(events[0].kind, "tamper")
        self.assertEqual(events[0].process, "clock_skew")

    async def test_admin_requires_boss(self):
        self.current_user = self.employee
        for method, url in (
            ("get", "/api/nanny/admin/devices"),
            ("post", "/api/nanny/admin/pairing-code"),
        ):
            response = await getattr(self.client, method)(url)
            self.assertEqual(response.status_code, 403, url)


if __name__ == "__main__":
    unittest.main()
