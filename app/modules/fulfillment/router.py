from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_any_permission
from app.core.rate_limit import get_client_ip
from app.db.session import get_db
from app.modules.fulfillment.schemas import (
    ShipmentListResponse,
    ShipmentQueueItemRead,
    ShipmentStatus,
    ShipmentUpdate,
)
from app.modules.fulfillment.service import ShipmentService
from app.modules.fulfillment.sse import fulfillment_stream_broker

router = APIRouter(prefix="/shipments", tags=["shipments"])


@router.get("", response_model=ShipmentListResponse)
def list_shipments(
    status_filter: Optional[ShipmentStatus] = Query(default=None, alias="status"),
    carrier_id: Optional[str] = Query(default=None),
    assigned_packer_user_id: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None, max_length=120),
    include_cancelled: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cursor: Optional[str] = Query(default=None, description="Cursor opaco de keyset pagination"),
    ctx: AuthContext = Depends(
        require_any_permission("fulfillment:view", "sales:view", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> ShipmentListResponse:
    """Cola FIFO filtrable de empaquetado y envíos del espacio."""
    return ShipmentService(db).list_shipments(
        ctx=ctx,
        status_filter=status_filter,
        carrier_id=carrier_id,
        assigned_packer_user_id=assigned_packer_user_id,
        q=q,
        include_cancelled=include_cancelled,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )


@router.get("/stream")
async def stream_shipments_events(
    max_events: Optional[int] = Query(default=None, ge=1, le=100),
    ctx: AuthContext = Depends(
        require_any_permission("fulfillment:view", "sales:view", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Canal SSE ligero autenticado para refrescar en vivo la cola del empaquetador."""
    tenant_id = ctx.tenant.id
    # Liberamos la conexión SQL de inmediato para que el stream SSE no retenga conexiones del pool.
    db.close()
    return StreamingResponse(
        fulfillment_stream_broker.event_generator(
            tenant_id,
            max_events=max_events,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{shipment_id}", response_model=ShipmentQueueItemRead)
def get_shipment(
    shipment_id: str,
    ctx: AuthContext = Depends(
        require_any_permission("fulfillment:view", "sales:view", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> ShipmentQueueItemRead:
    return ShipmentService(db).get_shipment(ctx=ctx, shipment_id=shipment_id)


@router.patch("/{shipment_id}", response_model=ShipmentQueueItemRead)
def update_shipment(
    shipment_id: str,
    payload: ShipmentUpdate,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_any_permission("fulfillment:pack", "sales:manage")),
    db: Session = Depends(get_db),
) -> ShipmentQueueItemRead:
    """Actualiza notas del empaquetador, transportista, tracking o avanza estado en 1 toque."""
    return ShipmentService(db).update_shipment(
        ctx=ctx,
        shipment_id=shipment_id,
        payload=payload,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )


@router.post("/{shipment_id}/label-printed", response_model=ShipmentQueueItemRead)
def mark_shipment_label_printed(
    shipment_id: str,
    request: Request,
    ctx: AuthContext = Depends(
        require_any_permission("fulfillment:print_label", "fulfillment:pack", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> ShipmentQueueItemRead:
    """Registra la marca temporal `label_printed_at` al abrir/imprimir la etiqueta o foto."""
    return ShipmentService(db).mark_label_printed(
        ctx=ctx,
        shipment_id=shipment_id,
        ip_address=get_client_ip(request),
    )


@router.get("/{shipment_id}/external-label")
def proxy_shipment_external_label(
    shipment_id: str,
    ctx: AuthContext = Depends(
        require_any_permission("fulfillment:view", "fulfillment:print_label", "fulfillment:pack", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> Response:
    """Proxy autenticado y seguro (anti-SSRF) de la URL de etiqueta externa para previsualizar e imprimir sin CORS."""
    data, media_type = ShipmentService(db).fetch_external_label(ctx=ctx, shipment_id=shipment_id)
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "Content-Disposition": "inline",
        },
    )
