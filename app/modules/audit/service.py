from typing import Any, Optional

from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.modules.audit.models import AuditLog
from app.modules.audit.repository import AuditRepository
from app.modules.audit.schemas import (
    AuditActorRead,
    AuditLogChangeRead,
    AuditLogListResponse,
    AuditLogRead,
)


def _coerce_detail_value(raw: Optional[str]) -> Any:
    if raw is None:
        return None
    if raw == "true":
        return True
    if raw == "false":
        return False
    return raw


class AuditService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.audit = AuditRepository(db)

    @staticmethod
    def _to_read(entry: AuditLog) -> AuditLogRead:
        change_items = [
            AuditLogChangeRead.model_validate(ch) for ch in (entry.changes or [])
        ]
        projected_details: Optional[dict[str, Any]] = (
            {ch.field_name: _coerce_detail_value(ch.new_value) for ch in change_items}
            if change_items
            else None
        )

        actor = (
            AuditActorRead.model_validate(entry.user)
            if entry.user is not None
            else None
        )
        return AuditLogRead(
            id=entry.id,
            action=entry.action,
            entity_type=entry.entity_type,
            entity_id=entry.entity_id,
            details=projected_details,
            changes=change_items,
            ip_address=entry.ip_address,
            actor=actor,
            created_at=entry.created_at,
        )

    def list_logs(
        self,
        ctx: AuthContext,
        action: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        cursor: Optional[str] = None,
    ) -> AuditLogListResponse:
        rows, total, has_more, next_cursor = self.audit.list_for_tenant(
            tenant_id=ctx.tenant.id,
            action=action,
            user_id=user_id,
            limit=limit,
            offset=offset,
            cursor=cursor,
        )
        return AuditLogListResponse(
            items=[self._to_read(r) for r in rows],
            total=total,
            limit=limit,
            offset=0 if cursor else offset,
            has_more=has_more,
            next_cursor=next_cursor,
        )
