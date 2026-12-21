"""
Модели StrictNanny: устройства учащегося, правила, события, команды и коды привязки.

Префикс `nanny_` — чтобы не путать с существующим функционалом `supervision`
(присмотр за людьми). Все отметки времени — наивные datetime (МСК для серверных,
UTC для `ts_utc` события).
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database.models import Base


class NannyDevice(Base):
    """ПК учащегося, на котором работает агент StrictNanny."""

    __tablename__ = "nanny_device"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey("user.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    os: Mapped[str | None] = mapped_column(String(100), nullable=True)
    hostname: Mapped[str | None] = mapped_column(String(100), nullable=True)
    agent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="offline")
    monitoring_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    paused_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    settings_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    config_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_window: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_process: Mapped[str | None] = mapped_column(String(200), nullable=True)
    offline_alerted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    paired_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NannyRule(Base):
    """Правило наблюдения. Тела правил хранятся в JSON-колонках."""

    __tablename__ = "nanny_rule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("nanny_device.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="warn")
    match_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    schedule_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    actions_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class NannyEvent(Base):
    """Событие, присланное агентом (совпадение с правилом, tamper, снимок по запросу)."""

    __tablename__ = "nanny_event"
    __table_args__ = (
        Index("ix_nanny_event_device_ts", "device_id", "ts_msk"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    device_id: Mapped[int] = mapped_column(
        ForeignKey("nanny_device.id"), nullable=False, index=True
    )
    rule_id: Mapped[int | None] = mapped_column(
        ForeignKey("nanny_rule.id"), nullable=True, index=True
    )
    rule_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False, default="event")
    ts_utc: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ts_msk: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    process: Mapped[str | None] = mapped_column(String(200), nullable=True)
    exe_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    window_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    video_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="info")
    notify: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    photo_sent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class NannyCommand(Base):
    """Команда агенту: reload_config, screenshot_now, restart_agent."""

    __tablename__ = "nanny_command"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("nanny_device.id"), nullable=False, index=True
    )
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class NannyPairing(Base):
    """Одноразовый код привязки ПК учащегося (живёт 15 минут)."""

    __tablename__ = "nanny_pairing"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(
        String(16), nullable=False, unique=True, index=True
    )
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey("user.id"), nullable=False, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
