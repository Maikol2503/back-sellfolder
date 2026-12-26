import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.models.audit_log import AuditLog
from app.repositories.audit_repository import AuditRepository
from app.schemas.audit import AuditActorRead, AuditLogListResponse, AuditLogRead


class AuditService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.audit = AuditRepository(db)

    @staticmethod
    def _to_read(entry: AuditLog) -> AuditLogRead:
        parsed_details: Optional[dict[str, Any]] = None
        if entry.details:
            try:
                loaded = json.loads(entry.details)
                if isinstance(loaded, dict):
                    parsed_details = loaded
            except json.JSONDecodeError:
                parsed_details = None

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
            details=parsed_details,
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
    ) -> AuditLogListResponse:
        rows, total = self.audit.list_for_tenant(
            tenant_id=ctx.tenant.id,
            action=action,
            user_id=user_id,
            limit=limit,
            offset=offset,
        )
        return AuditLogListResponse(
            items=[self._to_read(r) for r in rows],
            total=total,
            limit=limit,
            offset=offset,
            has_more=(offset + len(rows)) < total,
        )
