from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_permission
from app.db.session import get_db
from app.schemas.notification import (
    MarkAllReadResponse,
    NotificationListResponse,
    NotificationRead,
    UnreadCountResponse,
)
from app.services.notification_service import NotificationService

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationListResponse)
def list_notifications(
    only_unread: bool = Query(default=False),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> NotificationListResponse:
    """Lista paginada de notificaciones del usuario actual dentro de la tienda activa."""
    return NotificationService(db).list_notifications(
        ctx=ctx,
        only_unread=only_unread,
        limit=limit,
        offset=offset,
    )


@router.get("/unread-count", response_model=UnreadCountResponse)
def get_unread_count(
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> UnreadCountResponse:
    """Contador rápido de notificaciones sin leer para el menú lateral."""
    return NotificationService(db).get_unread_count(ctx)


@router.post("/{notification_id}/read", response_model=NotificationRead)
def mark_notification_read(
    notification_id: str,
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> NotificationRead:
    """Marca una notificación como leída."""
    return NotificationService(db).mark_read(ctx, notification_id)


@router.post("/read-all", response_model=MarkAllReadResponse)
def mark_all_notifications_read(
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> MarkAllReadResponse:
    """Marca todas las notificaciones pendientes del usuario como leídas."""
    return NotificationService(db).mark_all_read(ctx)
