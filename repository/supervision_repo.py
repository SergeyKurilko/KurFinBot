from datetime import datetime
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.models import Supervision, SupervisionCheck


class SupervisionRepository:
    """Доступ к данным сессий присмотра."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_supervision(
        self,
        requester_id: int,
        supervisor_id: int,
        reason: str,
        interval_minutes: int,
        created_at: datetime,
        next_check_at: datetime,
        latitude: Optional[float],
        longitude: Optional[float],
        location_at: Optional[datetime],
    ) -> Supervision:
        supervision = Supervision(
            requester_id=requester_id,
            supervisor_id=supervisor_id,
            reason=reason,
            interval_minutes=interval_minutes,
            status="active",
            created_at=created_at,
            next_check_at=next_check_at,
            missed_checks=0,
            last_latitude=latitude,
            last_longitude=longitude,
            location_at=location_at,
        )
        self.session.add(supervision)
        await self.session.flush()
        return supervision

    async def get_active_by_requester(
        self, requester_id: int
    ) -> Optional[Supervision]:
        stmt = (
            select(Supervision)
            .where(
                Supervision.requester_id == requester_id,
                Supervision.status == "active",
            )
            .order_by(Supervision.id.desc())
            .limit(1)
            .options(
                selectinload(Supervision.requester),
                selectinload(Supervision.supervisor),
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_active_due(self, now: datetime) -> list[Supervision]:
        stmt = (
            select(Supervision)
            .where(
                Supervision.status == "active",
                Supervision.next_check_at.is_not(None),
                Supervision.next_check_at <= now,
            )
            .order_by(Supervision.next_check_at)
            .options(
                selectinload(Supervision.requester),
                selectinload(Supervision.supervisor),
            )
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_pending_check(
        self, supervision_id: int
    ) -> Optional[SupervisionCheck]:
        stmt = (
            select(SupervisionCheck)
            .where(
                SupervisionCheck.supervision_id == supervision_id,
                SupervisionCheck.status == "pending",
            )
            .order_by(SupervisionCheck.id.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_due_pending_checks(self, now: datetime) -> list[SupervisionCheck]:
        stmt = (
            select(SupervisionCheck)
            .join(Supervision)
            .where(
                Supervision.status == "active",
                SupervisionCheck.status == "pending",
                SupervisionCheck.deadline_at <= now,
            )
            .order_by(SupervisionCheck.deadline_at)
            .options(
                selectinload(SupervisionCheck.supervision).selectinload(
                    Supervision.requester
                ),
                selectinload(SupervisionCheck.supervision).selectinload(
                    Supervision.supervisor
                ),
            )
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_check_with_supervision(
        self, check_id: int
    ) -> Optional[SupervisionCheck]:
        stmt = (
            select(SupervisionCheck)
            .where(SupervisionCheck.id == check_id)
            .options(
                selectinload(SupervisionCheck.supervision).selectinload(
                    Supervision.requester
                ),
                selectinload(SupervisionCheck.supervision).selectinload(
                    Supervision.supervisor
                ),
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_check(
        self,
        supervision_id: int,
        sent_at: datetime,
        deadline_at: datetime,
    ) -> SupervisionCheck:
        check = SupervisionCheck(
            supervision_id=supervision_id,
            sent_at=sent_at,
            deadline_at=deadline_at,
            status="pending",
        )
        self.session.add(check)
        await self.session.flush()
        return check

    async def cancel_pending_checks(self, supervision_id: int) -> None:
        await self.session.execute(
            update(SupervisionCheck)
            .where(
                SupervisionCheck.supervision_id == supervision_id,
                SupervisionCheck.status == "pending",
            )
            .values(status="cancelled")
        )
