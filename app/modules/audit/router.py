from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_owner
from app.db.session import get_db
from app.modules.audit.schemas import AuditLogListResponse
from app.modules.audit.service import AuditService

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("", response_model=AuditLogListResponse)
def list_audit_logs(
    action: Optional[str] = Query(default=None, max_length=64, description="Filtrar por acción, ej. FOLDER_TAKEN"),
    user_id: Optional[str] = Query(default=None, max_length=36, description="Filtrar por miembro del equipo"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cursor: Optional[str] = Query(default=None, description="Cursor opaco de keyset pagination"),
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> AuditLogListResponse:
    """Historial completo de actividad y seguridad de la tienda (exclusivo del dueño)."""
    return AuditService(db).list_logs(
        ctx=ctx,
        action=action,
        user_id=user_id,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )
