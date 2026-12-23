"""
Тесты бот-интерфейса StrictNanny (M2): тексты/клавиатуры, дайджест и сценарии
хэндлеров с фейковыми callback/message и реальной SQLite в temp-каталоге.

Запуск из корня проекта:
    .venv/bin/python -m unittest discover -s tests -v
"""
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("BOT_TOKEN", "123456:TEST_TOKEN")

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import database.nanny_models  # noqa: F401
from database.models import Base, User
from database.nanny_models import NannyCommand, NannyDevice
from handlers import nanny_callbacks as handlers
from handlers import nanny_views as views
from handlers.states import NannyStates
from keyboards import nanny_keyboards as kb
from keyboards.inline import boss_main_keyboard
from bot.config import config as bot_config
from services.nanny_digest_service import NannyDigestScheduler, build_digests
from services.nanny_pairing import decode_pairing_key, normalize_server_url
from services.nanny_service import (
    COMMAND_RELOAD_CONFIG,
    COMMAND_SCREENSHOT_NOW,
    NannyService,
)
from tests.test_nanny import JPEG_BYTES, FakeSender, make_event_in
from utils.time_utils import now_msk

PARENT_ID = 1001
EMPLOYEE_ID = 2002
OTHER_BOSS_ID = 3003
BOT_ID = 999


# ---------- Фейки Telegram ----------


class FakeMessage:
    def __init__(self, text: str | None = None, message_id: int = 1):
        self.text = text
        self.message_id = message_id
        self.edits: list[tuple[str, dict]] = []
        self.sent: list["FakeMessage"] = []

    async def edit_text(self, text: str, **kwargs):
        self.edits.append((text, kwargs))
        self.text = text

    async def answer(self, text: str, **kwargs):
        reply = FakeMessage(text=text, message_id=len(self.sent) + 10)
        await reply.edit_text(text, **kwargs)
        self.sent.append(reply)
        return reply

    async def delete(self):
        pass


class FakeCallback:
    def __init__(self, data: str, message: FakeMessage | None = None):
        self.data = data
        self.message = message or FakeMessage()
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text=None, show_alert: bool = False):
        self.answers.append((text, show_alert))


def kb_callbacks(markup) -> list[str]:
    if markup is None:
        return []
    return [
        btn.callback_data
        for row in markup.inline_keyboard
        for btn in row
        if btn.callback_data
    ]


def kb_texts(markup) -> list[str]:
    if markup is None:
        return []
    return [btn.text for row in markup.inline_keyboard for btn in row]


def last_edit(callback: FakeCallback) -> tuple[str, dict]:
    assert callback.message.edits, "сообщение не редактировалось"
    return callback.message.edits[-1]


# ---------- База ----------


async def create_test_db(tmpdir: str):
    path = Path(tmpdir) / "nanny_bot_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


class _BaseBotTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="nanny_bot_test_")
        self.engine, self.factory = await create_test_db(self.tmpdir)
        async with self.factory() as session:
            session.add_all(
                [
                    User(id=PARENT_ID, username="parent", is_boss=True),
                    User(id=OTHER_BOSS_ID, username="other_boss", is_boss=True),
                    User(id=EMPLOYEE_ID, username="employee", is_boss=False),
                ]
            )
            await session.commit()
        self.storage = MemoryStorage()
        self.state = FSMContext(
            storage=self.storage,
            key=StorageKey(bot_id=BOT_ID, chat_id=PARENT_ID, user_id=PARENT_ID),
        )
        self.parent = User(id=PARENT_ID, username="parent", is_boss=True)
        self.other_boss = User(id=OTHER_BOSS_ID, username="other", is_boss=True)
        self.employee = User(id=EMPLOYEE_ID, username="employee", is_boss=False)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    async def _do(self, fn, *args, **kwargs):
        import inspect

        needs_session = "session" in inspect.signature(fn).parameters
        async with self.factory() as session:
            if needs_session:
                kwargs["session"] = session
            return await fn(*args, **kwargs)

    async def _pair_device(self, owner_id: int = PARENT_ID, **kwargs) -> tuple[int, str]:
        async with self.factory() as session:
            service = NannyService(session)
            code, _ = await service.create_pairing_code(owner_id)
            device, token = await service.pair_device(code, **kwargs)
            return device.id, token

    async def _create_rule(self, device_id: int, **overrides):
        data = {
            "name": "YouTube — видео",
            "enabled": True,
            "priority": 100,
            "severity": "warn",
            "match": {"url_host": ["youtube.com"]},
            "schedule": {},
            "actions": {"notify": ["telegram"], "cooldown_s": 60},
        }
        data.update(overrides)
        async with self.factory() as session:
            service = NannyService(session)
            device = await session.get(NannyDevice, device_id)
            rule = await service.create_rule(device, data)
            return rule.id

    async def _add_event(self, device_id: int, *, ts_utc=None, notify=False, **overrides):
        if ts_utc is None:
            ts_utc = datetime.now(timezone.utc).replace(microsecond=0)
        payload = make_event_in(ts=ts_utc, notify=notify, **overrides)
        async with self.factory() as session:
            service = NannyService(session)
            device = await session.get(NannyDevice, device_id)
            event, _dup = await service.record_event(device, payload)
            return event.id


# ---------- Чистые функции ----------


class NannyViewsTests(unittest.TestCase):
    def test_pause_minutes_until_tomorrow(self):
        near_midnight = datetime(2026, 12, 21, 23, 30)
        self.assertEqual(
            views.compute_pause_minutes_until_tomorrow(near_midnight), 7 * 60 + 30
        )
        morning = datetime(2026, 12, 21, 6, 0)
        self.assertEqual(
            views.compute_pause_minutes_until_tomorrow(morning), 25 * 60
        )

    def test_parse_windows_input_valid_and_invalid(self):
        parsed = views.parse_windows_input("15:00-21:00, 08:00–14:00")
        self.assertEqual(
            parsed,
            [
                {"start": "08:00", "end": "14:00"},
                {"start": "15:00", "end": "21:00"},
            ],
        )
        for bad in (
            "",
            "8:00-9:00",
            "22:00-08:00",
            "08:00",
            "08:00-14:00, abc",
            "08:00-14:00, " * 10,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    views.parse_windows_input(bad)

    def test_build_schedule_payload(self):
        self.assertEqual(views.build_schedule_payload([], []), {})
        self.assertEqual(views.build_schedule_payload([3, 1], []), {"days": [1, 3]})
        windows = [{"start": "08:00", "end": "14:00"}]
        self.assertEqual(
            views.build_schedule_payload([], windows),
            {"days": [1, 2, 3, 4, 5, 6, 7], "windows": windows},
        )

    def test_humanize_schedule_and_match(self):
        self.assertEqual(views.humanize_schedule({}), "всегда")
        self.assertEqual(
            views.humanize_schedule({"days": [1, 2, 3, 4, 5, 6, 7]}),
            "ежедневно · весь день",
        )
        self.assertEqual(
            views.humanize_schedule(
                {"days": [1, 2, 3, 4, 5], "windows": [{"start": "08:00", "end": "14:00"}]}
            ),
            "Пн, Вт, Ср, Чт, Пт · 08:00–14:00",
        )
        self.assertEqual(
            views.humanize_match({"process": ["steam.exe", "game.exe"]}),
            "процесс: steam.exe, game.exe",
        )
        self.assertIn(
            "ИЛИ",
            views.humanize_match(
                {"any_of": [{"url_host": ["youtube.com"]}, {"window_title_re": "YouTube"}]}
            ),
        )

    def test_daily_digest_empty_and_filled(self):
        now = datetime(2026, 12, 21, 21, 0)
        day = datetime(2026, 12, 21, 0, 0)
        device = SimpleNamespace(
            name="ПК <учащегося>",
            monitoring_enabled=True,
            paused_until=None,
            last_seen_at=now - timedelta(minutes=1),
            status="watching",
        )
        empty = views.build_daily_digest_text(device, [], day, now)
        self.assertIn("Событий за сегодня нет", empty)
        self.assertIn("ПК &lt;учащегося&gt;", empty)

        events = [
            SimpleNamespace(
                kind="event",
                severity="warn",
                rule_name="YouTube <видео>",
                process="chrome.exe",
                domain="youtube.com",
                video_title="Урок физики",
                duration_s=120.0,
                ts_msk=now - timedelta(hours=3),
            ),
            SimpleNamespace(
                kind="event",
                severity="warn",
                rule_name="YouTube <видео>",
                process="chrome.exe",
                domain="youtube.com",
                video_title="Урок физики",
                duration_s=60.0,
                ts_msk=now - timedelta(hours=1),
            ),
            SimpleNamespace(
                kind="tamper",
                severity="alert",
                rule_name=None,
                process=None,
                domain=None,
                video_title=None,
                duration_s=None,
                ts_msk=now - timedelta(minutes=30),
            ),
        ]
        text = views.build_daily_digest_text(device, events, day, now)
        self.assertIn("Удаленный контроль за 21.12.2026", text)
        self.assertIn("Всего событий: 3", text)
        self.assertIn("YouTube &lt;видео&gt; — 2 (3 мин)", text)
        self.assertIn("Проверка защиты — 1", text)
        self.assertIn("chrome.exe ×2", text)
        self.assertIn("youtube.com ×2", text)
        self.assertIn("Урок физики", text)
        self.assertIn("tamper): 1", text)
        self.assertLessEqual(len(text), 4000)

    def test_events_text_empty_and_limits(self):
        device = SimpleNamespace(name="SON-PC")
        text = views.build_events_text(device, [], 0, 0, True)
        self.assertIn("Событий нет", text)

        def make(i):
            return SimpleNamespace(
                kind="event",
                severity="warn",
                rule_name=f"Правило {i} " + "x" * 200,
                process="chrome.exe",
                window_title="окно " + "y" * 500,
                video_title="видео " * 50,
                domain="youtube.com",
                url=None,
                duration_s=30,
                ts_msk=datetime(2026, 12, 21, 18, i % 60),
            )

        text = views.build_events_text(
            device, [make(i) for i in range(views.EVENTS_PAGE_SIZE)], 30, 0, False
        )
        self.assertIn("Показано 1–8 из 30", text)
        self.assertLessEqual(len(text), views.TEXT_LIMIT + 200)
        self.assertNotIn("<script>", views.build_events_text(
            device,
            [
                SimpleNamespace(
                    kind="event",
                    severity="info",
                    rule_name="<script>alert(1)</script>",
                    process="<b>",
                    window_title=None,
                    video_title=None,
                    domain=None,
                    url=None,
                    duration_s=None,
                    ts_msk=None,
                )
            ],
            1,
            0,
            False,
        ))

    def test_rule_card_escapes_and_shows_actions(self):
        device = SimpleNamespace(name="SON-PC")
        rule = SimpleNamespace(
            name="<b>Правило</b>",
            enabled=True,
            priority=100,
            severity="alert",
            match_json=json.dumps({"process": ["chrome.exe"]}),
            schedule_json=json.dumps(
                {"days": [1, 2, 3, 4, 5], "windows": [{"start": "08:00", "end": "14:00"}]}
            ),
            actions_json=json.dumps(
                {
                    "notify": ["telegram"],
                    "screenshot": {"max_width": 1280, "quality": 70},
                    "cooldown_s": 60,
                }
            ),
        )
        text = views.build_rule_card(device, rule)
        self.assertIn("&lt;b&gt;Правило&lt;/b&gt;", text)
        self.assertIn("процесс: chrome.exe", text)
        self.assertIn("Пн, Вт, Ср, Чт, Пт · 08:00–14:00", text)
        self.assertIn("📸 скриншот ≤1280px, q70", text)
        self.assertIn("не чаще раза в 1 мин", text)


class NannyKeyboardsTests(unittest.TestCase):
    def _device(self):
        return SimpleNamespace(
            id=42,
            name="ПК учащегося",
            monitoring_enabled=True,
            paused_until=None,
            last_seen_at=None,
            status="offline",
            os="Windows 11",
            hostname="SON-PC",
            agent_version="0.1.0",
            last_window=None,
            last_process=None,
            config_version=3,
        )

    def test_boss_main_menu_has_no_nanny_button(self):
        cbs = kb_callbacks(boss_main_keyboard)
        self.assertNotIn("nanny_menu", cbs)
        texts = kb_texts(boss_main_keyboard)
        self.assertFalse(any("Учёба" in t or "Удаленный контроль" in t for t in texts))

    def test_all_keyboards_fit_callback_limit(self):
        device = self._device()
        rule = SimpleNamespace(id=123456, name="Очень длинное правило " * 5, enabled=True, severity="warn")
        markups = [
            kb.nanny_entry_keyboard([device]),
            kb.nanny_entry_keyboard([]),
            kb.pairing_keyboard(True),
            kb.device_keyboard(device),
            kb.pause_menu_keyboard(device),
            kb.rules_keyboard(device, [rule, rule]),
            kb.rule_card_keyboard(device, rule),
            kb.rule_delete_keyboard(rule),
            kb.cancel_keyboard(),
            kb.rule_templates_keyboard(),
            kb.rule_severity_keyboard(),
            kb.rule_schedule_presets_keyboard(),
            kb.events_keyboard(device.id, 0, True, 8, 100),
            kb.schedule_list_keyboard(device, [rule]),
            kb.schedule_editor_keyboard(rule.id, [1, 2, 3]),
        ]
        for markup in markups:
            for data in kb_callbacks(markup):
                self.assertLessEqual(
                    len(data.encode("utf-8")), 64, f"callback_data слишком длинный: {data}"
                )

    def test_device_and_pause_keyboards_reflect_pause(self):
        device = self._device()
        active = kb_callbacks(kb.device_keyboard(device))
        self.assertIn("nanny_pause_menu:42", active)
        self.assertNotIn("nanny_resume:42", active)

        device.monitoring_enabled = False
        paused = kb_callbacks(kb.device_keyboard(device))
        self.assertIn("nanny_resume:42", paused)
        self.assertNotIn("nanny_pause_menu:42", paused)
        pause_menu = kb_callbacks(kb.pause_menu_keyboard(device))
        self.assertIn("nanny_resume:42", pause_menu)
        self.assertIn("nanny_pause:42:tomorrow", pause_menu)


class NannyWebAppMenuTests(unittest.TestCase):
    def test_menu_button_renamed_and_last(self):
        app_js = (ROOT / "webapp/static/app.js").read_text(encoding="utf-8")
        self.assertIn("Удаленный контроль", app_js)
        self.assertNotIn("Учёба", app_js)
        boss_block = app_js.split("if (window.currentUser?.is_boss) {", 1)[1].split("} else {", 1)[0]
        self.assertLess(
            boss_block.index('id="supervisionButton"'),
            boss_block.index('id="nannyButton"'),
        )

    def test_nanny_ui_renamed_and_client_methods_present(self):
        nanny_js = (ROOT / "webapp/static/modules/nanny/nanny.js").read_text(encoding="utf-8")
        api_js = (ROOT / "webapp/static/modules/nanny/nanny_api.js").read_text(encoding="utf-8")
        self.assertIn("Удаленный контроль", nanny_js)
        self.assertNotIn("Учёба", nanny_js)
        for method in (
            "deleteDevice(",
            "getSettings(",
            "updateSettings(",
            "getReport(",
            "restartAgent(",
        ):
            self.assertIn(method, api_js)


# ---------- Дайджест ----------


class NannyDigestTests(_BaseBotTest):
    async def test_build_digests_only_today_and_active_devices(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        now = now_msk()
        today_event = datetime.combine(now.date(), datetime.min.time()) + timedelta(hours=12)
        today_utc = today_event.replace(tzinfo=timezone.utc)
        yesterday_utc = today_utc - timedelta(days=1)

        await self._add_event(device_id, ts_utc=yesterday_utc, rule_name=None, process="old.exe")
        await self._add_event(device_id, ts_utc=today_utc, process="chrome.exe", notify=False)

        digests = await build_digests(now=now, session_factory=self.factory)
        self.assertEqual(len(digests), 1)
        chat_id, text = digests[0]
        self.assertEqual(chat_id, PARENT_ID)
        self.assertIn("SON-PC", text)
        self.assertIn("Всего событий: 1", text)
        self.assertIn("chrome.exe ×1", text)
        self.assertNotIn("old.exe", text)

        # устройство в паузе — дайджест не шлём
        async with self.factory() as session:
            service = NannyService(session)
            device = await session.get(NannyDevice, device_id)
            await service.pause_device(device, 600, now=now)
        self.assertEqual(
            await build_digests(now=now, session_factory=self.factory), []
        )

    async def test_scheduler_sends_digest_and_survives_error(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        now = now_msk()
        today_utc = datetime.combine(now.date(), datetime.min.time()).replace(
            tzinfo=timezone.utc
        ) + timedelta(hours=10)
        await self._add_event(device_id, ts_utc=today_utc, process="steam.exe")

        sent = []

        class GoodBot:
            async def send_message(self, **kwargs):
                sent.append(kwargs)

        count = await NannyDigestScheduler.run_daily_digest(
            GoodBot(), now=now, session_factory=self.factory
        )
        self.assertEqual(count, 1)
        self.assertEqual(sent[0]["chat_id"], PARENT_ID)
        self.assertEqual(sent[0]["parse_mode"], "HTML")
        self.assertIn("Удаленный контроль за", sent[0]["text"])
        self.assertIn("steam.exe", sent[0]["text"])

        class BadBot:
            async def send_message(self, **kwargs):
                raise RuntimeError("telegram is down")

        count = await NannyDigestScheduler.run_daily_digest(
            BadBot(), now=now, session_factory=self.factory
        )
        self.assertEqual(count, 0)


# ---------- Хэндлеры: устройства, пауза, события ----------


class NannyHandlersTests(_BaseBotTest):
    async def test_empty_menu_and_pairing_code_from_bot(self):
        cb = FakeCallback("nanny_menu")
        await self._do(handlers.nanny_menu, cb, state=self.state, db_user=self.parent)
        text, kwargs = last_edit(cb)
        self.assertIn("Пока ни один ПК не привязан", text)
        self.assertIn("nanny_pair", kb_callbacks(kwargs["reply_markup"]))
        self.assertEqual(cb.answers, [(None, False)])

        cb = FakeCallback("nanny_pair")
        await self._do(handlers.nanny_pair, cb, state=self.state, db_user=self.parent)
        text, kwargs = last_edit(cb)
        match = re.search(r"<code>(SN1\.[A-Za-z0-9_-]+)</code>", text)
        self.assertIsNotNone(match, text)
        pairing = decode_pairing_key(match.group(1))
        server_url = normalize_server_url(bot_config.webapp_url)
        self.assertEqual(pairing.url, server_url)
        self.assertIn(f"<code>{server_url}</code>", text)
        self.assertIn("python -m strictnanny pair", text)
        code = pairing.code
        self.assertRegex(code, r"^[A-Z0-9]{8}$")

        # ключ из бота реально работает для привязки (код извлекается из ключа)
        async with self.factory() as session:
            device, token = await NannyService(session).pair_device(
                code, hostname="SON-PC", os="Windows 11", agent_version="0.1.0"
            )
            device_id = device.id
        self.assertTrue(token.startswith("sn_"))

        # после привязки меню открывает карточку единственного устройства
        cb = FakeCallback("nanny_menu")
        await self._do(handlers.nanny_menu, cb, state=self.state, db_user=self.parent)
        text, kwargs = last_edit(cb)
        self.assertIn("SON-PC", text)
        self.assertIn("ещё не подключался", text)
        self.assertIn(f"nanny_device:{device_id}", kb_callbacks(kwargs["reply_markup"]))
        self.assertIn("nanny_pair", self._entry_callbacks())

        # heartbeat делает устройство онлайн в карточке
        async with self.factory() as session:
            device = await session.get(NannyDevice, device_id)
            await NannyService(session).heartbeat(
                device,
                status="watching",
                current_window="YouTube - Google Chrome",
                current_process="chrome.exe",
            )
        cb = FakeCallback(f"nanny_device:{device_id}")
        await self._do(
            handlers.nanny_device_card, cb, state=self.state, db_user=self.parent
        )
        text, _ = last_edit(cb)
        self.assertIn("на связи", text)
        self.assertIn("chrome.exe", text)
        self.assertIn("YouTube - Google Chrome", text)

    def _entry_callbacks(self):
        return kb_callbacks(kb.nanny_entry_keyboard([SimpleNamespace(id=1, name="x")]))

    async def test_pause_resume_tomorrow_and_screenshot(self):
        device_id, _ = await self._pair_device(name="SON-PC")

        cb = FakeCallback(f"nanny_pause:{device_id}:30")
        await self._do(
            handlers.nanny_pause_apply, cb, state=self.state, db_user=self.parent
        )
        text, kwargs = last_edit(cb)
        self.assertIn("пауза до", text)
        self.assertIn("nanny_resume:{0}".format(device_id), kb_callbacks(kwargs["reply_markup"]))
        self.assertEqual(cb.answers[-1][0], "⏸ Пауза на 30 мин")

        async with self.factory() as session:
            device = await session.get(NannyDevice, device_id)
            self.assertTrue(NannyService(session).is_paused(device))
            self.assertGreater(device.config_version, 1)
            pending = await NannyService(session).take_pending_commands(device_id)
            self.assertTrue(any(c.type == COMMAND_RELOAD_CONFIG for c in pending))

        cb = FakeCallback(f"nanny_pause:{device_id}:tomorrow")
        await self._do(
            handlers.nanny_pause_apply, cb, state=self.state, db_user=self.parent
        )
        self.assertEqual(cb.answers[-1][0], "⏸ Пауза до завтра 07:00")
        async with self.factory() as session:
            device = await session.get(NannyDevice, device_id)
            expected = now_msk().date() + timedelta(days=1)
            self.assertEqual(device.paused_until.date(), expected)
            self.assertEqual(device.paused_until.hour, 7)

        cb = FakeCallback(f"nanny_resume:{device_id}")
        await self._do(handlers.nanny_resume, cb, state=self.state, db_user=self.parent)
        text, _ = last_edit(cb)
        self.assertNotIn("пауза", text.lower())
        self.assertEqual(cb.answers[-1][0], "▶️ Наблюдение возобновлено")

        cb = FakeCallback(f"nanny_pause:{device_id}:off")
        await self._do(
            handlers.nanny_pause_apply, cb, state=self.state, db_user=self.parent
        )
        self.assertEqual(cb.answers[-1][0], "⏹ Наблюдение выключено до ручного включения")
        async with self.factory() as session:
            device = await session.get(NannyDevice, device_id)
            self.assertFalse(device.monitoring_enabled)

        # снимок экрана: команда в очередь, пользователю алерт
        async with self.factory() as session:
            await NannyService(session).take_pending_commands(device_id)
        cb = FakeCallback(f"nanny_screenshot:{device_id}")
        await self._do(
            handlers.nanny_screenshot, cb, state=self.state, db_user=self.parent
        )
        notice, alert = cb.answers[-1]
        self.assertTrue(alert)
        self.assertIn("ПК сейчас не на связи", notice)
        async with self.factory() as session:
            pending = await NannyService(session).take_pending_commands(device_id)
            self.assertEqual([c.type for c in pending], [COMMAND_SCREENSHOT_NOW])

    async def test_events_screen_filter_pagination_and_refresh(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        now = now_msk()
        today_noon = datetime.combine(now.date(), datetime.min.time()) + timedelta(hours=12)
        for i in range(9):
            await self._add_event(
                device_id,
                ts_utc=today_noon.replace(tzinfo=timezone.utc),
                process="chrome.exe",
                window_title=f"окно {i}",
                video_title="Урок",
                domain="youtube.com",
                duration_s=30,
            )
        # вчерашнее событие не попадает в фильтр «за сегодня»
        await self._add_event(
            device_id,
            ts_utc=(today_noon - timedelta(days=2)).replace(tzinfo=timezone.utc),
            process="old.exe",
        )

        cb = FakeCallback(f"nanny_events:{device_id}:0:1")
        await self._do(handlers.nanny_events, cb, state=self.state, db_user=self.parent)
        text, kwargs = last_edit(cb)
        self.assertIn("за сегодня", text)
        self.assertIn("Показано 1–8 из 9", text)
        self.assertNotIn("old.exe", text)
        cbs = kb_callbacks(kwargs["reply_markup"])
        self.assertIn(f"nanny_events:{device_id}:8:1", cbs)
        self.assertIn(f"nanny_events:{device_id}:0:0", cbs)  # переключить на «все»

        cb = FakeCallback(f"nanny_events:{device_id}:8:1")
        await self._do(handlers.nanny_events, cb, state=self.state, db_user=self.parent)
        text, kwargs = last_edit(cb)
        self.assertIn("Показано 9–9 из 9", text)
        self.assertNotIn(f"nanny_events:{device_id}:16:1", kb_callbacks(kwargs["reply_markup"]))

        cb = FakeCallback(f"nanny_events:{device_id}:0:0")
        await self._do(handlers.nanny_events, cb, state=self.state, db_user=self.parent)
        text, _ = last_edit(cb)
        self.assertIn("из 10", text)
        self.assertNotIn("old.exe", text)  # самое старое событие на второй странице

        cb = FakeCallback(f"nanny_events:{device_id}:8:0")
        await self._do(handlers.nanny_events, cb, state=self.state, db_user=self.parent)
        text, _ = last_edit(cb)
        self.assertIn("Показано 9–10 из 10", text)
        self.assertIn("old.exe", text)

        # устаревший offset сбрасывается на первую страницу
        cb = FakeCallback(f"nanny_events:{device_id}:100:0")
        await self._do(handlers.nanny_events, cb, state=self.state, db_user=self.parent)
        text, _ = last_edit(cb)
        self.assertIn("Показано 1–8 из 10", text)

    async def test_permissions_and_foreign_devices(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        rule_id = await self._create_rule(device_id)

        # сотрудник не босс
        cb = FakeCallback("nanny_menu")
        await self._do(
            handlers.nanny_menu, cb, state=self.state, db_user=self.employee
        )
        self.assertEqual(cb.message.edits, [])
        self.assertEqual(cb.answers[-1][1], True)
        self.assertIn("Только для боссов", cb.answers[-1][0])

        # чужой босс не видит устройство и правило
        cb = FakeCallback(f"nanny_device:{device_id}")
        await self._do(
            handlers.nanny_device_card, cb, state=self.state, db_user=self.other_boss
        )
        self.assertEqual(cb.message.edits, [])
        self.assertIn("не найдено", cb.answers[-1][0])

        cb = FakeCallback(f"nanny_rule:{rule_id}")
        await self._do(
            handlers.nanny_rule_card, cb, state=self.state, db_user=self.other_boss
        )
        self.assertEqual(cb.message.edits, [])
        self.assertIn("не найдено", cb.answers[-1][0])

        cb = FakeCallback(f"nanny_pause:{device_id}:30")
        await self._do(
            handlers.nanny_pause_apply, cb, state=self.state, db_user=self.other_boss
        )
        self.assertIn("не найдено", cb.answers[-1][0])
        async with self.factory() as session:
            device = await session.get(NannyDevice, device_id)
            self.assertFalse(NannyService(session).is_paused(device))

    # ---------- Мастер правил ----------

    async def _start_rule_wizard(
        self, device_id: int, name: str = "YouTube — видео"
    ) -> None:
        cb = FakeCallback(f"nanny_rule_new:{device_id}")
        await self._do(
            handlers.nanny_rule_new, cb, state=self.state, db_user=self.parent
        )
        self.assertEqual(await self.state.get_state(), NannyStates.nanny_rule_name.state)
        msg = FakeMessage(name)
        await self._do(
            handlers.nanny_rule_name_input, msg, state=self.state, db_user=self.parent
        )
        self.assertEqual(await self.state.get_state(), NannyStates.nanny_rule_match.state)
        self.assertTrue(msg.sent)
        self.assertIn(
            "nanny_tpl:youtube", kb_callbacks(msg.sent[-1].edits[-1][1]["reply_markup"])
        )

    async def test_rule_wizard_youtube_full_flow(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        await self._start_rule_wizard(device_id)

        cb = FakeCallback("nanny_tpl:youtube")
        await self._do(handlers.nanny_rule_template, cb, state=self.state, db_user=self.parent)
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_rule_severity.state
        )
        self.assertIn("nanny_sev:warn", kb_callbacks(last_edit(cb)[1]["reply_markup"]))

        cb = FakeCallback("nanny_sev:warn")
        await self._do(handlers.nanny_rule_severity, cb, state=self.state, db_user=self.parent)
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_rule_schedule.state
        )
        self.assertIn(
            "nanny_rsched:weekdays_8_14", kb_callbacks(last_edit(cb)[1]["reply_markup"])
        )

        cb = FakeCallback("nanny_rsched:weekdays_8_14")
        await self._do(
            handlers.nanny_rule_finish, cb, state=self.state, db_user=self.parent
        )
        self.assertIsNone(await self.state.get_state())
        text, kwargs = last_edit(cb)
        self.assertIn("YouTube — видео", text)
        self.assertIn("Пн, Вт, Ср, Чт, Пт · 08:00–14:00", text)
        self.assertIn("скриншот", text)
        self.assertIn("создано", cb.answers[-1][0])
        self.assertIn("nanny_rules:{0}".format(device_id), kb_callbacks(kwargs["reply_markup"]))

        async with self.factory() as session:
            service = NannyService(session)
            device = await session.get(NannyDevice, device_id)
            rules = await service.list_rules(device_id)
            self.assertEqual(len(rules), 1)
            rule = rules[0]
            self.assertEqual(rule.name, "YouTube — видео")
            self.assertEqual(rule.severity, "warn")
            self.assertEqual(
                json.loads(rule.match_json),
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
            )
            self.assertEqual(
                json.loads(rule.schedule_json),
                {"days": [1, 2, 3, 4, 5], "windows": [{"start": "08:00", "end": "14:00"}]},
            )
            actions = json.loads(rule.actions_json)
            self.assertEqual(actions["notify"], ["telegram"])
            self.assertEqual(actions["screenshot"], {"max_width": 1280, "quality": 70})
            self.assertEqual(actions["cooldown_s"], 60)
            # правило попадает в конфиг агента
            config = await service.build_config(device)
            self.assertEqual([r["name"] for r in config["rules"]], ["YouTube — видео"])
            self.assertEqual(device.config_version, 2)

    async def test_rule_wizard_custom_process_and_window(self):
        device_id, _ = await self._pair_device(name="SON-PC")

        # свой процесс
        await self._start_rule_wizard(device_id, "Steam — игры")
        cb = FakeCallback("nanny_tpl:process")
        await self._do(handlers.nanny_rule_template, cb, state=self.state, db_user=self.parent)
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_rule_process.state
        )
        msg = FakeMessage("steam.exe, game.exe, steam.exe")
        await self._do(
            handlers.nanny_rule_process_input, msg, state=self.state, db_user=self.parent
        )
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_rule_severity.state
        )
        cb = FakeCallback("nanny_sev:alert")
        await self._do(handlers.nanny_rule_severity, cb, state=self.state, db_user=self.parent)
        cb = FakeCallback("nanny_rsched:always")
        await self._do(handlers.nanny_rule_finish, cb, state=self.state, db_user=self.parent)

        # своё окно с regex-спецсимволами
        await self._start_rule_wizard(device_id, "Окно Steam")
        cb = FakeCallback("nanny_tpl:window")
        await self._do(handlers.nanny_rule_template, cb, state=self.state, db_user=self.parent)
        self.assertEqual(await self.state.get_state(), NannyStates.nanny_rule_window.state)
        msg = FakeMessage("Steam (Beta) +")
        await self._do(handlers.nanny_rule_window_input, msg, state=self.state, db_user=self.parent)
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_rule_severity.state
        )
        cb = FakeCallback("nanny_sev:info")
        await self._do(handlers.nanny_rule_severity, cb, state=self.state, db_user=self.parent)
        cb = FakeCallback("nanny_rsched:everyday_8_22")
        await self._do(handlers.nanny_rule_finish, cb, state=self.state, db_user=self.parent)

        async with self.factory() as session:
            rules = await NannyService(session).list_rules(device_id)
        self.assertEqual(len(rules), 2)
        by_name = {r.name: r for r in rules}
        proc_rule = by_name["Steam — игры"]
        self.assertEqual(
            json.loads(proc_rule.match_json), {"process": ["steam.exe", "game.exe"]}
        )
        self.assertEqual(proc_rule.severity, "alert")
        self.assertEqual(json.loads(proc_rule.schedule_json), {})
        window_rule = by_name["Окно Steam"]
        self.assertEqual(
            json.loads(window_rule.match_json),
            {"window_title_re": re.escape("Steam (Beta) +")},
        )
        self.assertEqual(window_rule.severity, "info")
        self.assertEqual(
            json.loads(window_rule.schedule_json),
            {"days": [1, 2, 3, 4, 5, 6, 7], "windows": [{"start": "08:00", "end": "22:00"}]},
        )

    async def test_rule_wizard_validation_errors_and_cancel(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        cb = FakeCallback(f"nanny_rule_new:{device_id}")
        await self._do(handlers.nanny_rule_new, cb, state=self.state, db_user=self.parent)

        # пустое имя
        msg = FakeMessage("   ")
        await self._do(handlers.nanny_rule_name_input, msg, state=self.state, db_user=self.parent)
        self.assertEqual(await self.state.get_state(), NannyStates.nanny_rule_name.state)
        self.assertIn("от 1 до 100", msg.sent[-1].text)

        msg = FakeMessage("A" * 101)
        await self._do(handlers.nanny_rule_name_input, msg, state=self.state, db_user=self.parent)
        self.assertEqual(await self.state.get_state(), NannyStates.nanny_rule_name.state)

        msg = FakeMessage("Правило")
        await self._do(handlers.nanny_rule_name_input, msg, state=self.state, db_user=self.parent)
        cb = FakeCallback("nanny_tpl:process")
        await self._do(handlers.nanny_rule_template, cb, state=self.state, db_user=self.parent)

        msg = FakeMessage(", ,")
        await self._do(handlers.nanny_rule_process_input, msg, state=self.state, db_user=self.parent)
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_rule_process.state
        )
        self.assertIn("от 1 до 50", msg.sent[-1].text)

        # отмена возвращает к списку правил
        cb = FakeCallback("nanny_cancel")
        await self._do(handlers.nanny_cancel, cb, state=self.state, db_user=self.parent)
        self.assertIsNone(await self.state.get_state())
        text, kwargs = last_edit(cb)
        self.assertIn("Правил пока нет", text)
        self.assertIn(f"nanny_rule_new:{device_id}", kb_callbacks(kwargs["reply_markup"]))
        self.assertEqual(cb.answers[-1][0], "Отменено")

        # устаревшая сессия мастера
        cb = FakeCallback("nanny_tpl:youtube")
        await self._do(handlers.nanny_rule_template, cb, state=self.state, db_user=self.parent)
        self.assertEqual(cb.message.edits, [])
        self.assertIn("устарела", cb.answers[-1][0])

    async def test_rule_toggle_delete_and_cancel_restores_rules(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        rule_id = await self._create_rule(device_id)

        cb = FakeCallback(f"nanny_rule_toggle:{rule_id}")
        await self._do(
            handlers.nanny_rule_toggle, cb, state=self.state, db_user=self.parent
        )
        self.assertIn("выключено", last_edit(cb)[0])
        self.assertEqual(cb.answers[-1][0], "⏸ Правило выключено")
        async with self.factory() as session:
            rule = await NannyService(session).repo.get_rule(rule_id)
            self.assertFalse(rule.enabled)
            device = await session.get(NannyDevice, device_id)
            self.assertEqual(device.config_version, 3)  # 2 после создания правила + 1

        cb = FakeCallback(f"nanny_rule_toggle:{rule_id}")
        await self._do(
            handlers.nanny_rule_toggle, cb, state=self.state, db_user=self.parent
        )
        self.assertIn("включено", last_edit(cb)[0])

        cb = FakeCallback(f"nanny_rule_delete:{rule_id}")
        await self._do(
            handlers.nanny_rule_delete_ask, cb, state=self.state, db_user=self.parent
        )
        text, kwargs = last_edit(cb)
        self.assertIn("Удалить правило", text)
        self.assertIn(
            f"nanny_rule_delete_yes:{rule_id}", kb_callbacks(kwargs["reply_markup"])
        )

        cb = FakeCallback(f"nanny_rule_delete_yes:{rule_id}")
        await self._do(
            handlers.nanny_rule_delete_confirm, cb, state=self.state, db_user=self.parent
        )
        text, kwargs = last_edit(cb)
        self.assertIn("Правил пока нет", text)
        self.assertEqual(cb.answers[-1][0], "🗑 Правило удалено")
        async with self.factory() as session:
            self.assertEqual(await NannyService(session).list_rules(device_id), [])

    # ---------- Расписание ----------

    async def test_schedule_editor_flow(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        rule_id = await self._create_rule(
            device_id,
            schedule={
                "days": [1, 2],
                "windows": [{"start": "08:00", "end": "14:00"}],
            },
        )

        # список расписаний
        cb = FakeCallback(f"nanny_schedule:{device_id}")
        await self._do(
            handlers.nanny_schedule_list, cb, state=self.state, db_user=self.parent
        )
        text, kwargs = last_edit(cb)
        self.assertIn("Пн, Вт · 08:00–14:00", text)
        self.assertIn(f"nanny_sched:{rule_id}", kb_callbacks(kwargs["reply_markup"]))

        # открыть редактор
        cb = FakeCallback(f"nanny_sched:{rule_id}")
        await self._do(handlers.nanny_schedule_open, cb, state=self.state, db_user=self.parent)
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_schedule_edit.state
        )
        text, kwargs = last_edit(cb)
        self.assertIn("Пн, Вт · 08:00–14:00", text)
        cbs = kb_callbacks(kwargs["reply_markup"])
        self.assertIn(f"nanny_sched_day:{rule_id}:1", cbs)
        self.assertIn(f"nanny_sched_done:{rule_id}", cbs)

        # переключаем среду (день 3)
        cb = FakeCallback(f"nanny_sched_day:{rule_id}:3")
        await self._do(
            handlers.nanny_schedule_toggle_day, cb, state=self.state, db_user=self.parent
        )
        text, kwargs = last_edit(cb)
        self.assertIn("Пн, Вт, Ср · 08:00–14:00", text)
        self.assertIn("✅ Ср", kb_texts(kwargs["reply_markup"]))
        # снимаем понедельник
        cb = FakeCallback(f"nanny_sched_day:{rule_id}:1")
        await self._do(
            handlers.nanny_schedule_toggle_day, cb, state=self.state, db_user=self.parent
        )
        self.assertIn("Вт, Ср · 08:00–14:00", last_edit(cb)[0])

        # «весь день» без окон
        cb = FakeCallback(f"nanny_sched_allday:{rule_id}")
        await self._do(
            handlers.nanny_schedule_allday, cb, state=self.state, db_user=self.parent
        )
        self.assertIn("Вт, Ср · весь день", last_edit(cb)[0])

        # задать окна: сначала ошибка ввода, потом корректно
        cb = FakeCallback(f"nanny_sched_windows:{rule_id}")
        await self._do(
            handlers.nanny_schedule_windows_ask, cb, state=self.state, db_user=self.parent
        )
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_schedule_windows.state
        )
        self.assertIn("ЧЧ:ММ-ЧЧ:ММ", last_edit(cb)[0])

        bad = FakeMessage("8:00-9:00")
        await self._do(
            handlers.nanny_schedule_windows_input, bad, state=self.state, db_user=self.parent
        )
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_schedule_windows.state
        )
        self.assertIn("Неверный интервал", bad.sent[-1].text)

        good = FakeMessage("15:00-21:00, 08:00-14:00")
        await self._do(
            handlers.nanny_schedule_windows_input, good, state=self.state, db_user=self.parent
        )
        self.assertEqual(
            await self.state.get_state(), NannyStates.nanny_schedule_edit.state
        )
        editor_text, editor_kwargs = good.sent[-1].edits[-1]
        self.assertIn("Вт, Ср · 08:00–14:00, 15:00–21:00", editor_text)
        self.assertIn(
            f"nanny_sched_done:{rule_id}", kb_callbacks(editor_kwargs["reply_markup"])
        )

        # сохранить
        cb = FakeCallback(f"nanny_sched_done:{rule_id}")
        await self._do(handlers.nanny_schedule_done, cb, state=self.state, db_user=self.parent)
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(cb.answers[-1][0], "✅ Расписание сохранено")
        self.assertIn("Вт, Ср · 08:00–14:00, 15:00–21:00", last_edit(cb)[0])
        async with self.factory() as session:
            rule = await NannyService(session).repo.get_rule(rule_id)
            self.assertEqual(
                json.loads(rule.schedule_json),
                {
                    "days": [2, 3],
                    "windows": [
                        {"start": "08:00", "end": "14:00"},
                        {"start": "15:00", "end": "21:00"},
                    ],
                },
            )

    async def test_schedule_always_and_days_default_for_windows(self):
        device_id, _ = await self._pair_device(name="SON-PC")
        rule_id = await self._create_rule(
            device_id,
            schedule={"days": [1], "windows": [{"start": "09:00", "end": "10:00"}]},
        )
        # «Всегда» → {} сохраняется
        cb = FakeCallback(f"nanny_sched:{rule_id}")
        await self._do(handlers.nanny_schedule_open, cb, state=self.state, db_user=self.parent)
        cb = FakeCallback(f"nanny_sched_always:{rule_id}")
        await self._do(
            handlers.nanny_schedule_always, cb, state=self.state, db_user=self.parent
        )
        self.assertIn("всегда", last_edit(cb)[0])
        cb = FakeCallback(f"nanny_sched_done:{rule_id}")
        await self._do(handlers.nanny_schedule_done, cb, state=self.state, db_user=self.parent)
        async with self.factory() as session:
            rule = await NannyService(session).repo.get_rule(rule_id)
            self.assertEqual(json.loads(rule.schedule_json), {})

        # окна без выбранных дней → дни 1..7
        cb = FakeCallback(f"nanny_sched:{rule_id}")
        await self._do(handlers.nanny_schedule_open, cb, state=self.state, db_user=self.parent)
        cb = FakeCallback(f"nanny_sched_windows:{rule_id}")
        await self._do(
            handlers.nanny_schedule_windows_ask, cb, state=self.state, db_user=self.parent
        )
        msg = FakeMessage("08:00-09:00")
        await self._do(
            handlers.nanny_schedule_windows_input, msg, state=self.state, db_user=self.parent
        )
        cb = FakeCallback(f"nanny_sched_done:{rule_id}")
        await self._do(handlers.nanny_schedule_done, cb, state=self.state, db_user=self.parent)
        async with self.factory() as session:
            rule = await NannyService(session).repo.get_rule(rule_id)
            self.assertEqual(
                json.loads(rule.schedule_json),
                {"days": [1, 2, 3, 4, 5, 6, 7], "windows": [{"start": "08:00", "end": "09:00"}]},
            )

    async def test_tamper_alert_forced_to_parent(self):
        """tamper всегда уходит родителю (notify=true даже если агент прислал false)."""
        from webapp.api.nanny_schemas import NannyEventIn

        device_id, _ = await self._pair_device(name="SON-PC")
        event = NannyEventIn(
            uid=uuid.uuid4().hex,
            ts=datetime.now(timezone.utc),
            kind="tamper",
            notify=False,
        )
        self.assertTrue(event.notify is False)

        async with self.factory() as session:
            device = await session.get(NannyDevice, device_id)
            db_event, dup = await NannyService(session).record_event(device, event)
            self.assertFalse(dup)
            self.assertTrue(db_event.notify)
            self.assertEqual(db_event.severity, "alert")


if __name__ == "__main__":
    unittest.main()
