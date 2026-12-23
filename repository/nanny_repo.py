"""Доступ к данным StrictNanny (nanny_* таблицы)."""
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.nanny_models import (
    NannyCommand,
    NannyDevice,
    NannyEvent,
    NannyPairing,
    NannyRule,
)


class NannyRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    # ---------- Устройства ----------

    async def get_device(self, device_id: int) -> NannyDevice | None:
        return await self.session.get(NannyDevice, device_id)

    async def get_device_by_token_hash(self, token_hash: str) -> NannyDevice | None:
        result = await self.session.execute(
            select(NannyDevice).where(NannyDevice.token_hash == token_hash)
        )
        return result.scalar_one_or_none()

    async def list_devices_by_owner(self, owner_user_id: int) -> list[NannyDevice]:
        result = await self.session.execute(
            select(NannyDevice)
            .where(NannyDevice.owner_user_id == owner_user_id)
            .order_by(NannyDevice.id)
        )
        return list(result.scalars().all())

    async def list_all_devices(self) -> list[NannyDevice]:
        result = await self.session.execute(
            select(NannyDevice).order_by(NannyDevice.id)
        )
        return list(result.scalars().all())

    # ---------- Правила ----------

    async def get_rule(self, rule_id: int) -> NannyRule | None:
        return await self.session.get(NannyRule, rule_id)

    async def list_rules(
        self, device_id: int, only_enabled: bool = False
    ) -> list[NannyRule]:
        stmt = select(NannyRule).where(NannyRule.device_id == device_id)
        if only_enabled:
            stmt = stmt.where(NannyRule.enabled.is_(True))
        stmt = stmt.order_by(NannyRule.priority.desc(), NannyRule.id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    # ---------- События ----------

    async def get_event(self, event_id: int) -> NannyEvent | None:
        return await self.session.get(NannyEvent, event_id)

    async def get_event_by_uid(self, uid: str) -> NannyEvent | None:
        result = await self.session.execute(
            select(NannyEvent).where(NannyEvent.uid == uid)
        )
        return result.scalar_one_or_none()

    async def get_recent_clock_skew_event(
        self, device_id: int, since
    ) -> NannyEvent | None:
        stmt = (
            select(NannyEvent)
            .where(
                NannyEvent.device_id == device_id,
                NannyEvent.kind == "tamper",
                NannyEvent.process == "clock_skew",
                NannyEvent.created_at >= since,
            )
            .order_by(NannyEvent.created_at.desc(), NannyEvent.id.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    def _events_filters(
        device_id: int,
        date_from=None,
        date_to=None,
        rule_id: int | None = None,
        severity: str | None = None,
    ) -> list:
        filters = [NannyEvent.device_id == device_id]
        if date_from is not None:
            filters.append(NannyEvent.ts_msk >= date_from)
        if date_to is not None:
            filters.append(NannyEvent.ts_msk < date_to)
        if rule_id is not None:
            filters.append(NannyEvent.rule_id == rule_id)
        if severity:
            filters.append(NannyEvent.severity == severity)
        return filters

    async def list_events(
        self,
        device_id: int,
        date_from=None,
        date_to=None,
        rule_id: int | None = None,
        severity: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[NannyEvent]:
        stmt = (
            select(NannyEvent)
            .where(
                *self._events_filters(
                    device_id, date_from, date_to, rule_id, severity
                )
            )
            .order_by(NannyEvent.ts_msk.desc(), NannyEvent.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def count_events(
        self,
        device_id: int,
        date_from=None,
        date_to=None,
        rule_id: int | None = None,
        severity: str | None = None,
    ) -> int:
        stmt = (
            select(func.count())
            .select_from(NannyEvent)
            .where(
                *self._events_filters(
                    device_id, date_from, date_to, rule_id, severity
                )
            )
        )
        result = await self.session.execute(stmt)
        return int(result.scalar_one())

    async def count_pending_commands(self, device_id: int) -> int:
        result = await self.session.execute(
            select(func.count())
            .select_from(NannyCommand)
            .where(
                NannyCommand.device_id == device_id,
                NannyCommand.status == "pending",
            )
        )
        return int(result.scalar_one())

    # ---------- Команды ----------

    async def get_command(self, command_id: int) -> NannyCommand | None:
        return await self.session.get(NannyCommand, command_id)

    async def list_pending_commands(
        self, device_id: int, after_id: int = 0, limit: int = 20
    ) -> list[NannyCommand]:
        stmt = (
            select(NannyCommand)
            .where(
                NannyCommand.device_id == device_id,
                NannyCommand.status == "pending",
                NannyCommand.id > after_id,
            )
            .order_by(NannyCommand.id)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_commands_for_delivery(
        self,
        device_id: int,
        after_id: int = 0,
        limit: int = 20,
        redeliver_before=None,
    ) -> list[NannyCommand]:
        """Новые pending-команды и зависшие delivered без ack старше порога."""
        status_filter = NannyCommand.status == "pending"
        if redeliver_before is not None:
            status_filter = or_(
                status_filter,
                and_(
                    NannyCommand.status == "delivered",
                    NannyCommand.delivered_at.is_not(None),
                    NannyCommand.delivered_at <= redeliver_before,
                ),
            )
        stmt = (
            select(NannyCommand)
            .where(
                NannyCommand.device_id == device_id,
                NannyCommand.id > after_id,
                status_filter,
            )
            .order_by(NannyCommand.id)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    # ---------- Пейринг ----------

    async def get_pairing_by_code(self, code: str) -> NannyPairing | None:
        result = await self.session.execute(
            select(NannyPairing).where(NannyPairing.code == code)
        )
        return result.scalar_one_or_none()
