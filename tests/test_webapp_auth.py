"""
Тесты проверки подписи Telegram WebApp initData (webapp/api/auth.py).

Запуск из корня проекта:
    .venv/bin/python -m unittest discover -s tests -v
"""
import asyncio
import hashlib
import hmac
import json
import os
import sys
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# bot.config читает окружение на этапе импорта
os.environ.setdefault("BOT_TOKEN", "123456:TEST_TOKEN")
os.environ.setdefault("POLAND_PROXY_URL", "socks5://127.0.0.1:1080")

from fastapi import HTTPException
from fastapi.testclient import TestClient

from database.models import User
from webapp.api import auth as auth_module
from webapp.api.auth import (
    INIT_DATA_MAX_AGE_SECONDS,
    InitDataError,
    get_current_user,
    verify_telegram_init_data,
)

TEST_TOKEN = "123456:TEST_TOKEN"
TEST_USER = {
    "id": 111111111,
    "first_name": "Иван",
    "last_name": "Петров",
    "username": "ivan_p",
    "language_code": "ru",
}


def sign_fields(fields: dict, bot_token: str = TEST_TOKEN) -> str:
    """Считает hash по алгоритму Telegram."""
    data_check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256
    ).digest()
    return hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def make_init_data(
    user: dict | None = None,
    auth_date: int | None = None,
    bot_token: str = TEST_TOKEN,
    **extra: str,
) -> str:
    fields = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(
            TEST_USER if user is None else user,
            separators=(",", ":"),
            ensure_ascii=False,
        ),
        **extra,
    }
    fields["hash"] = sign_fields(fields, bot_token)
    return urlencode(fields)


def tamper(init_data: str, **changes: str) -> str:
    """Меняет поля initData, не пересчитывая подпись."""
    fields = dict(parse_qsl(init_data, keep_blank_values=True))
    fields.update(changes)
    return urlencode(fields)


class VerifyInitDataTests(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.init_data = make_init_data(auth_date=int(self.now))

    def verify(self, init_data, **kwargs):
        kwargs.setdefault("bot_token", TEST_TOKEN)
        kwargs.setdefault("now", self.now)
        return verify_telegram_init_data(init_data, **kwargs)

    def test_valid_init_data_returns_user(self):
        result = self.verify(self.init_data)
        self.assertEqual(result["id"], TEST_USER["id"])
        self.assertEqual(result["username"], "ivan_p")
        self.assertEqual(result["first_name"], "Иван")
        self.assertEqual(result["language_code"], "ru")

    def test_valid_with_blank_optional_field(self):
        init_data = make_init_data(auth_date=int(self.now), signature="")
        self.assertEqual(self.verify(init_data)["id"], TEST_USER["id"])

    def test_valid_with_unicode_username(self):
        user = {**TEST_USER, "first_name": "Иван", "username": "иван"}
        init_data = make_init_data(user=user, auth_date=int(self.now))
        result = self.verify(init_data)
        self.assertEqual(result["username"], "иван")

    def test_tampered_user_rejected(self):
        tampered = tamper(
            self.init_data,
            user=json.dumps({**TEST_USER, "id": 222222222}, separators=(",", ":")),
        )
        with self.assertRaises(InitDataError):
            self.verify(tampered)

    def test_tampered_other_field_rejected(self):
        tampered = tamper(self.init_data, auth_date=str(int(self.now) + 1))
        with self.assertRaises(InitDataError):
            self.verify(tampered)

    def test_tampered_hash_rejected(self):
        tampered = tamper(self.init_data, hash="0" * 64)
        with self.assertRaises(InitDataError):
            self.verify(tampered)

    def test_signed_with_other_bot_token_rejected(self):
        foreign = make_init_data(auth_date=int(self.now), bot_token="999:OTHER")
        with self.assertRaises(InitDataError):
            self.verify(foreign)

    def test_expired_auth_date_rejected(self):
        old = make_init_data(auth_date=int(self.now) - INIT_DATA_MAX_AGE_SECONDS - 60)
        with self.assertRaises(InitDataError):
            self.verify(old)

    def test_future_auth_date_rejected(self):
        future = make_init_data(auth_date=int(self.now) + 3600)
        with self.assertRaises(InitDataError):
            self.verify(future)

    def test_missing_hash_rejected(self):
        fields = dict(parse_qsl(self.init_data, keep_blank_values=True))
        fields.pop("hash")
        with self.assertRaises(InitDataError):
            self.verify(urlencode(fields))

    def test_missing_auth_date_rejected(self):
        fields = dict(parse_qsl(self.init_data, keep_blank_values=True))
        fields.pop("auth_date")
        fields.pop("hash")
        fields["hash"] = sign_fields(fields)
        with self.assertRaises(InitDataError):
            self.verify(urlencode(fields))

    def test_missing_user_rejected(self):
        fields = dict(parse_qsl(self.init_data, keep_blank_values=True))
        fields.pop("user")
        fields.pop("hash")
        fields["hash"] = sign_fields(fields)
        with self.assertRaises(InitDataError):
            self.verify(urlencode(fields))

    def test_user_without_id_rejected(self):
        init_data = make_init_data(user={"username": "no_id"}, auth_date=int(self.now))
        with self.assertRaises(InitDataError):
            self.verify(init_data)

    def test_malformed_init_data_rejected(self):
        with self.assertRaises(InitDataError):
            self.verify("not-a-query-string")

    def test_empty_init_data_rejected(self):
        with self.assertRaises(InitDataError):
            self.verify("")

    def test_duplicate_field_rejected(self):
        with self.assertRaises(InitDataError):
            self.verify(self.init_data + "&user=%7B%22id%22%3A1%7D")


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _FakeSession:
    def __init__(self, user):
        self._user = user

    async def execute(self, stmt):
        return _FakeResult(self._user)


class CurrentUserDependencyTests(unittest.TestCase):
    def setUp(self):
        self._original_token = auth_module.config.token
        auth_module.config.token = TEST_TOKEN
        self.addCleanup(setattr, auth_module.config, "token", self._original_token)

    def test_invalid_init_data_returns_401(self):
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(get_current_user(init_data="user=%7B%7D&hash=bad", session=None))
        self.assertEqual(ctx.exception.status_code, 401)

    def test_unknown_user_returns_403(self):
        init_data = make_init_data()
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(get_current_user(init_data=init_data, session=_FakeSession(None)))
        self.assertEqual(ctx.exception.status_code, 403)

    def test_known_user_returned(self):
        user = User(id=TEST_USER["id"], username="ivan_p", is_boss=False)
        init_data = make_init_data()
        got = asyncio.run(
            get_current_user(init_data=init_data, session=_FakeSession(user))
        )
        self.assertIs(got, user)


class VerifyEndpointTests(unittest.TestCase):
    """/api/auth/verify целиком: подпись проверяется до обращения к БД."""

    @classmethod
    def setUpClass(cls):
        from webapp.main import app

        cls.app = app
        cls.client = TestClient(app)

    def setUp(self):
        from database.database import get_db_session

        self._original_token = auth_module.config.token
        auth_module.config.token = TEST_TOKEN
        self.addCleanup(setattr, auth_module.config, "token", self._original_token)

        self.user = User(id=TEST_USER["id"], username="ivan_p", is_boss=True)

        async def override_db():
            yield _FakeSession(self.user)

        self.app.dependency_overrides[get_db_session] = override_db
        self.addCleanup(self.app.dependency_overrides.pop, get_db_session, None)

    def post_verify(self, init_data):
        headers = {} if init_data is None else {"X-Telegram-Init-Data": init_data}
        return self.client.post("/api/auth/verify", headers=headers)

    def test_valid_data_returns_user(self):
        response = self.post_verify(make_init_data())
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["user"]["telegram_id"], TEST_USER["id"])
        self.assertEqual(payload["user"]["username"], "ivan_p")
        self.assertTrue(payload["user"]["is_boss"])

    def test_forged_data_returns_401(self):
        forged = tamper(make_init_data(), user=json.dumps({"id": 999}))
        response = self.post_verify(forged)
        self.assertEqual(response.status_code, 401)

    def test_missing_header_returns_422(self):
        response = self.post_verify(None)
        self.assertEqual(response.status_code, 422)

    def test_unknown_user_returns_403(self):
        self.user = None  # override_db отдаст _FakeSession(None)
        response = self.post_verify(make_init_data())
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
