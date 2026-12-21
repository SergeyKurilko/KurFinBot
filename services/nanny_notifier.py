"""
Доставка уведомлений StrictNanny в Telegram.

Скриншоты НЕ сохраняются на сервере: байты JPEG живут только в памяти задачи,
пока идёт отправка в чат; после отправки (или ошибки) выбрасываются.

Очередь — отдельная на каждый чат (FIFO), между сообщениями пауза не меньше
`min_interval_s`, чтобы не упираться в лимиты Telegram (~1 сообщение/сек в чат).
"""
from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from typing import Any, Protocol

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import BufferedInputFile

from bot.config import config
from database.database import async_session_factory
from services.nanny_service import NannyService, format_duration

logger = logging.getLogger(__name__)

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096


class TelegramSender(Protocol):
    async def send_message(self, chat_id: int, text: str) -> None: ...

    async def send_photo(self, chat_id: int, photo: bytes, caption: str) -> None: ...


class AiogramSender:
    """Боевой отправитель: отдельный Bot webapp-процесса (только send*, без polling)."""

    def __init__(self, token: str | None = None, proxy: str | None = None):
        proxy_url = config.proxy if proxy is None else proxy
        session = AiohttpSession(proxy=proxy_url) if proxy_url else AiohttpSession()
        self._bot = Bot(
            token=token or config.token,
            default=DefaultBotProperties(parse_mode="HTML"),
            session=session,
        )

    async def send_message(self, chat_id: int, text: str) -> None:
        await self._bot.send_message(
            chat_id, text, disable_web_page_preview=True
        )

    async def send_photo(self, chat_id: int, photo: bytes, caption: str) -> None:
        await self._bot.send_photo(
            chat_id,
            BufferedInputFile(photo, filename="screen.jpg"),
            caption=caption,
        )

    async def close(self) -> None:
        await self._bot.session.close()


@dataclass
class DeliveryResult:
    notified: bool
    photo_sent: bool = False
    error: str | None = None


@dataclass
class DeliveryJob:
    chat_id: int
    text: str
    photo: bytes | None = None
    event_id: int | None = None
    future: asyncio.Future | None = None


class NannyNotifier:
    def __init__(
        self,
        sender: TelegramSender,
        session_factory=async_session_factory,
        *,
        min_interval_s: float = 1.05,
        max_attempts: int = 3,
        retry_delay_s: float = 1.5,
        max_retry_after_s: float = 15.0,
    ):
        self._sender = sender
        self._session_factory = session_factory
        self._min_interval_s = min_interval_s
        self._max_attempts = max_attempts
        self._retry_delay_s = retry_delay_s
        self._max_retry_after_s = max_retry_after_s
        self._queues: dict[int, asyncio.Queue] = {}
        self._workers: dict[int, asyncio.Task] = {}
        self._closed = False

    def submit(self, job: DeliveryJob) -> asyncio.Future:
        """Ставит задачу в очередь чата. Возвращает Future[DeliveryResult]."""
        if self._closed:
            raise RuntimeError("NannyNotifier is closed")
        loop = asyncio.get_running_loop()
        job.future = loop.create_future()
        queue = self._queues.get(job.chat_id)
        if queue is None:
            queue = asyncio.Queue()
            self._queues[job.chat_id] = queue
            self._workers[job.chat_id] = loop.create_task(
                self._worker(job.chat_id, queue),
                name=f"nanny-notifier-{job.chat_id}",
            )
        queue.put_nowait(job)
        return job.future

    async def close(self) -> None:
        self._closed = True
        for task in self._workers.values():
            task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers.values(), return_exceptions=True)
        self._workers.clear()
        self._queues.clear()

    async def _worker(self, chat_id: int, queue: asyncio.Queue) -> None:
        while True:
            job: DeliveryJob = await queue.get()
            try:
                result = await self._deliver(job)
            except asyncio.CancelledError:
                if job.future is not None and not job.future.done():
                    job.future.set_result(
                        DeliveryResult(False, False, "cancelled")
                    )
                raise
            except Exception as e:  # noqa: BLE001
                logger.exception("Неожиданная ошибка доставки nanny-уведомления")
                result = DeliveryResult(False, False, str(e))
            finally:
                queue.task_done()

            if job.event_id is not None:
                try:
                    await self._persist_event_flags(job.event_id, result)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "Не удалось сохранить статус доставки события %s",
                        job.event_id,
                    )
            if job.future is not None and not job.future.done():
                job.future.set_result(result)
            await asyncio.sleep(self._min_interval_s)

    async def _deliver(self, job: DeliveryJob) -> DeliveryResult:
        last_error: str | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                if job.photo is not None:
                    await self._sender.send_photo(job.chat_id, job.photo, job.text)
                    return DeliveryResult(True, True)
                await self._sender.send_message(job.chat_id, job.text)
                return DeliveryResult(True, False)

            except TelegramRetryAfter as e:
                last_error = f"flood control {e.retry_after}s"
                logger.warning(
                    "Telegram flood control %s с, чат %s", e.retry_after, job.chat_id
                )
                if e.retry_after <= self._max_retry_after_s and attempt < self._max_attempts:
                    await asyncio.sleep(e.retry_after)
                    continue
                break

            except TelegramBadRequest as e:
                last_error = str(e)
                if job.photo is not None:
                    # фото не принято (битое/слишком большое) — пробуем только текст
                    logger.warning(
                        "Фото не принято Telegram (%s), отправляю только текст", e
                    )
                    job.photo = None
                    try:
                        await self._sender.send_message(job.chat_id, job.text)
                        return DeliveryResult(True, False)
                    except Exception as text_error:  # noqa: BLE001
                        last_error = str(text_error)
                        logger.warning("Текст тоже не отправлен: %s", text_error)
                        if attempt < self._max_attempts:
                            await asyncio.sleep(self._retry_delay_s * attempt)
                            continue
                        break
                logger.error(
                    "Telegram отклонил сообщение в чат %s: %s", job.chat_id, e
                )
                break

            except TelegramForbiddenError as e:
                # бот заблокирован пользователем и т.п. — ретраить бессмысленно
                last_error = str(e)
                logger.warning(
                    "Telegram запретил отправку в чат %s: %s", job.chat_id, e
                )
                break

            except TelegramNetworkError as e:
                last_error = str(e)
                logger.warning(
                    "Сетевая ошибка Telegram (попытка %s/%s): %s",
                    attempt,
                    self._max_attempts,
                    e,
                )
                if attempt < self._max_attempts:
                    await asyncio.sleep(self._retry_delay_s * attempt)
                    continue
                break

            except TelegramAPIError as e:
                last_error = str(e)
                logger.error(
                    "Ошибка Telegram API при отправке в чат %s: %s", job.chat_id, e
                )
                break

            except Exception as e:  # noqa: BLE001 — таймауты/сеть на уровне aiohttp
                last_error = str(e)
                logger.warning(
                    "Ошибка отправки (попытка %s/%s): %s",
                    attempt,
                    self._max_attempts,
                    e,
                )
                if attempt < self._max_attempts:
                    await asyncio.sleep(self._retry_delay_s * attempt)
                    continue
                break

        return DeliveryResult(False, False, last_error)

    async def _persist_event_flags(
        self, event_id: int, result: DeliveryResult
    ) -> None:
        async with self._session_factory() as session:
            await NannyService(session).mark_event_delivery(
                event_id, result.notified, result.photo_sent
            )


# ---------- Форматирование сообщений (HTML, всё пользовательское экранируется) ----------


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=False)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def format_event_caption(device_name: str, event: Any) -> str:
    """Подпись к фото/тексту события. Принимает NannyEvent или объект с теми же полями."""
    kind = getattr(event, "kind", "event") or "event"
    severity = getattr(event, "severity", "info") or "info"
    icon = {"alert": "🚨", "warn": "⚠️"}.get(severity, "ℹ️")
    if kind == "tamper":
        icon = "🛡"

    title = getattr(event, "rule_name", None)
    if kind == "tamper":
        title = title or "Проверка защиты"
    elif kind == "screenshot":
        title = title or "Снимок экрана по запросу"
    elif not title:
        title = "StrictNanny"

    lines = [f"{icon} <b>{_escape(title)}</b> · {_escape(device_name)}"]

    process = getattr(event, "process", None)
    window = getattr(event, "window_title", None)
    if process or window:
        parts = []
        if process:
            parts.append(f"<code>{_escape(_truncate(str(process), 60))}</code>")
        if window:
            parts.append(_escape(_truncate(str(window), 160)))
        lines.append("🖥 " + " — ".join(parts))

    video = getattr(event, "video_title", None)
    if video:
        lines.append(f"🎬 {_escape(_truncate(str(video), 160))}")

    link = getattr(event, "domain", None) or getattr(event, "url", None)
    if link:
        lines.append(f"🔗 {_escape(_truncate(str(link), 160))}")

    duration = getattr(event, "duration_s", None)
    if duration:
        lines.append(f"⏱ {format_duration(duration)}")

    ts = getattr(event, "ts_msk", None)
    if ts is not None:
        lines.append(f"🕒 {ts.strftime('%d.%m %H:%M:%S')}")

    return _truncate("\n".join(lines), CAPTION_LIMIT)


def format_offline_alert(device_name: str, silent_minutes: int) -> str:
    return _truncate(
        "🔴 <b>Агент не на связи</b>\n"
        f"💻 {_escape(device_name)}\n"
        f"Нет сигнала {silent_minutes} мин. Проверьте, запущен ли StrictNanny "
        "на компьютере.",
        MESSAGE_LIMIT,
    )


def format_online_again(device_name: str) -> str:
    return _truncate(
        f"🟢 <b>Агент снова на связи</b>\n💻 {_escape(device_name)}",
        MESSAGE_LIMIT,
    )
