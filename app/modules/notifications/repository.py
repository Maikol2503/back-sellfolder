from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification


class NotificationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def add(self, notification: Notification) -> Notification:
        self.db.add(notification)
        return notification

    def count_unread(self, tenant_id: str, user_id: str) -> int:
        stmt = (
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.tenant_id == tenant_id,
                Notification.recipient_user_id == user_id,
                Notification.is_read.is_(False),
            )
        )
        return int(self.db.scalar(stmt) or 0)

    def list_for_user(
        self,
        tenant_id: str,
        user_id: str,
        only_unread: bool = False,
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[Notification], int, int]:
        filters = [
            Notification.tenant_id == tenant_id,
            Notification.recipient_user_id == user_id,
        ]
        if only_unread:
            filters.append(Notification.is_read.is_(False))

        total = int(
            self.db.scalar(select(func.count()).select_from(Notification).where(*filters)) or 0
        )
        unread_count = self.count_unread(tenant_id, user_id)

        rows_stmt = (
            select(Notification)
            .where(*filters)
            .order_by(Notification.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list(self.db.scalars(rows_stmt).all())
        return rows, total, unread_count

    def get_by_id_for_user(
        self,
        tenant_id: str,
        user_id: str,
        notification_id: str,
    ) -> Optional[Notification]:
        stmt = select(Notification).where(
            Notification.id == notification_id,
            Notification.tenant_id == tenant_id,
            Notification.recipient_user_id == user_id,
        )
        return self.db.scalar(stmt)

    def mark_all_read(self, tenant_id: str, user_id: str) -> int:
        now = datetime.now(timezone.utc)
        stmt = (
            update(Notification)
            .where(
                Notification.tenant_id == tenant_id,
                Notification.recipient_user_id == user_id,
                Notification.is_read.is_(False),
            )
            .values(is_read=True, read_at=now, updated_at=now)
        )
        result = self.db.execute(stmt)
        return int(result.rowcount or 0)

    def purge_old_for_user(
        self,
        tenant_id: str,
        user_id: str,
        read_retention_days: int = 15,
        max_retention_days: int = 30,
    ) -> int:
        """Elimina notificaciones vistas antiguas (>15 días) o cualquier notificación >30 días."""
        now = datetime.now(timezone.utc)
        read_cutoff = now - timedelta(days=read_retention_days)
        max_cutoff = now - timedelta(days=max_retention_days)
        stmt = delete(Notification).where(
            Notification.tenant_id == tenant_id,
            Notification.recipient_user_id == user_id,
            or_(
                Notification.created_at < max_cutoff,
                and_(
                    Notification.is_read.is_(True),
                    Notification.created_at < read_cutoff,
                ),
            ),
        )
        result = self.db.execute(stmt)
        return int(result.rowcount or 0)
