from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.pagination import (
    compute_next_cursor,
    decode_keyset_cursor,
    keyset_predicate,
)
from app.modules.audit.models import AuditLog, AuditLogChange


def _serialize_audit_value(value: Any) -> Optional[str]:
    """Convierte valores escalares a texto plano normalizado (sin serializar objetos JSON)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item) for item in value)
    return str(value)


class AuditRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def log(
        self,
        action: str,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        entity_type: Optional[str] = None,
        entity_id: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
        changes: Optional[list[tuple[str, Any, Any]]] = None,
        ip_address: Optional[str] = None,
    ) -> AuditLog:
        entry = AuditLog(
            tenant_id=tenant_id,
            user_id=user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            ip_address=ip_address,
        )
        self.db.add(entry)
        self.db.flush()

        change_rows: list[AuditLogChange] = []
        if changes:
            for field_name, old_val, new_val in changes:
                clean_field = str(field_name).strip()[:100]
                if not clean_field:
                    continue
                change_rows.append(
                    AuditLogChange(
                        audit_log_id=entry.id,
                        field_name=clean_field,
                        old_value=_serialize_audit_value(old_val),
                        new_value=_serialize_audit_value(new_val),
                    )
                )

        if details:
            for field_name, new_val in details.items():
                clean_field = str(field_name).strip()[:100]
                if not clean_field or new_val is None:
                    continue
                change_rows.append(
                    AuditLogChange(
                        audit_log_id=entry.id,
                        field_name=clean_field,
                        old_value=None,
                        new_value=_serialize_audit_value(new_val),
                    )
                )

        if change_rows:
            self.db.add_all(change_rows)
            self.db.flush()

        return entry

    def list_for_tenant(
        self,
        tenant_id: str,
        action: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        cursor: Optional[str] = None,
    ) -> tuple[list[AuditLog], int, bool, Optional[str]]:
        filters = [AuditLog.tenant_id == tenant_id]
        if action:
            filters.append(AuditLog.action == action.strip().upper())
        if user_id:
            filters.append(AuditLog.user_id == user_id)

        total_stmt = select(func.count()).select_from(AuditLog).where(*filters)
        total = int(self.db.scalar(total_stmt) or 0)

        page_filters = list(filters)
        if cursor:
            cursor_ts, cursor_id = decode_keyset_cursor(cursor)
            dialect = self.db.get_bind().dialect.name if self.db.get_bind() is not None else ""
            page_filters.append(
                keyset_predicate(
                    AuditLog.created_at,
                    AuditLog.id,
                    cursor_ts,
                    cursor_id,
                    direction="desc",
                    naive_ts=(dialect == "sqlite"),
                )
            )

        items_stmt = (
            select(AuditLog)
            .options(joinedload(AuditLog.user), selectinload(AuditLog.changes))
            .where(*page_filters)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(limit + 1)
        )
        if not cursor and offset > 0:
            items_stmt = items_stmt.offset(offset)
        raw_items = list(self.db.scalars(items_stmt).all())
        items, has_more, next_cursor = compute_next_cursor(
            raw_items,
            limit,
            ts_getter=lambda r: r.created_at,
            id_getter=lambda r: r.id,
        )
        return items, total, has_more, next_cursor
