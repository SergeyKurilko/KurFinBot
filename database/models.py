from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Integer,
    DateTime,
    ForeignKey,
    String,
    CheckConstraint,
)
from sqlalchemy.orm import DeclarativeBase, mapped_column, Mapped, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    """Пользователь"""

    __tablename__ = "user"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    is_boss: Mapped[bool] = mapped_column(Boolean, default=False)
    username: Mapped[str] = mapped_column(nullable=False)

    # Добавляем обратную связь
    money: Mapped["Money"] = relationship("Money", back_populates="user", uselist=False)


class Money(Base):
    """Вознаграждение"""

    __tablename__ = "money"
    id: Mapped[int] = mapped_column(primary_key=True)
    balance: Mapped[int] = mapped_column(Integer)
    scores: Mapped[int] = mapped_column(Integer)
    daily_reward: Mapped[int] = mapped_column(Integer)
    last_reward: Mapped[datetime] = mapped_column(DateTime)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))

    # Добавляем связь
    user: Mapped["User"] = relationship("User", back_populates="money")


class CashAccount(Base):
    __tablename__ = "cash_account"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(50), nullable=False)
    balance: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(nullable=False, default="RUB")
    __table_args__ = (CheckConstraint("balance >= 0", name="check_balance_positive"),)


class Supervision(Base):
    """Сессия присмотра: один пользователь присматривает за другим."""

    __tablename__ = "supervision"
    id: Mapped[int] = mapped_column(primary_key=True)
    requester_id: Mapped[int] = mapped_column(
        ForeignKey("user.id"), nullable=False, index=True
    )
    supervisor_id: Mapped[int] = mapped_column(
        ForeignKey("user.id"), nullable=False, index=True
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    missed_checks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_latitude: Mapped[float | None] = mapped_column(nullable=True)
    last_longitude: Mapped[float | None] = mapped_column(nullable=True)
    location_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    requester: Mapped["User"] = relationship(
        "User", foreign_keys=[requester_id]
    )
    supervisor: Mapped["User"] = relationship(
        "User", foreign_keys=[supervisor_id]
    )
    checks: Mapped[list["SupervisionCheck"]] = relationship(
        "SupervisionCheck", back_populates="supervision"
    )


class SupervisionCheck(Base):
    """Очередная проверка состояния пользователя."""

    __tablename__ = "supervision_check"
    id: Mapped[int] = mapped_column(primary_key=True)
    supervision_id: Mapped[int] = mapped_column(
        ForeignKey("supervision.id"), nullable=False, index=True
    )
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    alert_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    telegram_message_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )

    supervision: Mapped["Supervision"] = relationship(
        "Supervision", back_populates="checks"
    )
