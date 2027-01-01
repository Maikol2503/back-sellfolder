from datetime import datetime
from typing import Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_any_permission, require_permission
from app.core.image_security import sanitize_display_filename
from app.core.rate_limit import get_client_ip
from app.db.session import get_db
from app.modules.sales.schemas import (
    SaleAttachmentKind,
    SaleAttachmentRead,
    SaleAttachmentSignedUrlResponse,
    SaleCreate,
    SaleDetailRead,
    SaleListResponse,
    SaleSkuLookupResponse,
    SaleStatus,
    SaleUpdate,
)
from app.modules.sales.service import SaleService

router = APIRouter(prefix="/sales", tags=["sales"])


@router.get("", response_model=SaleListResponse)
def list_sales(
    q: Optional[str] = Query(default=None, max_length=120),
    status_filter: Optional[SaleStatus] = Query(default=None, alias="status"),
    shipment_status: Optional[str] = Query(default=None, max_length=200),
    marketplace_id: Optional[str] = Query(default=None),
    seller_user_id: Optional[str] = Query(default=None, description="Filtrar ventas por vendedor ('me' o user_id)"),
    is_external_product: Optional[bool] = Query(default=None),
    is_exported_excel: Optional[bool] = Query(default=None),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    include_deleted: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cursor: Optional[str] = Query(default=None, description="Cursor opaco de keyset pagination"),
    ctx: AuthContext = Depends(
        require_any_permission("sales:view", "fulfillment:view", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> SaleListResponse:
    """Lista las ventas del espacio con filtros por texto, estado, canal, vendedor y fechas."""
    resolved_seller_user_id = ctx.user.id if seller_user_id == "me" else seller_user_id
    return SaleService(db).list_sales(
        ctx=ctx,
        q=q,
        status_filter=status_filter,
        shipment_status=shipment_status,
        marketplace_id=marketplace_id,
        seller_user_id=resolved_seller_user_id,
        is_external_product=is_external_product,
        is_exported_excel=is_exported_excel,
        date_from=date_from,
        date_to=date_to,
        include_deleted=include_deleted,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )


@router.post("", response_model=SaleDetailRead, status_code=status.HTTP_201_CREATED)
def create_sale(
    payload: SaleCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_any_permission("sales:create", "sales:manage")),
    db: Session = Depends(get_db),
) -> SaleDetailRead:
    """Registra una venta interna (catálogo) o externa, evitando doble venta activa y emitiendo SaleRegistered."""
    return SaleService(db).create_sale(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )


@router.get("/lookup-sku", response_model=SaleSkuLookupResponse)
def lookup_sale_sku(
    sku: str = Query(..., min_length=1, max_length=64),
    ctx: AuthContext = Depends(
        require_any_permission("sales:view", "sales:create", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> SaleSkuLookupResponse:
    """Busca un SKU en el catálogo del espacio para previsualizar título y foto de portada al crear una venta."""
    return SaleService(db).lookup_sku(ctx=ctx, sku=sku)


@router.get("/{sale_id}", response_model=SaleDetailRead)
def get_sale(
    sale_id: str,
    ctx: AuthContext = Depends(
        require_any_permission("sales:view", "fulfillment:view", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> SaleDetailRead:
    return SaleService(db).get_sale(ctx=ctx, sale_id=sale_id)


@router.patch("/{sale_id}", response_model=SaleDetailRead)
def update_sale(
    sale_id: str,
    payload: SaleUpdate,
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> SaleDetailRead:
    return SaleService(db).update_sale(
        ctx=ctx,
        sale_id=sale_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.post("/{sale_id}/toggle-excel", response_model=SaleDetailRead)
def toggle_sale_excel(
    sale_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_any_permission("sales:create", "sales:manage")),
    db: Session = Depends(get_db),
) -> SaleDetailRead:
    """Marca o desmarca en 1 toque si la venta ya fue registrada en el Excel."""
    return SaleService(db).toggle_excel_exported(
        ctx=ctx,
        sale_id=sale_id,
        ip_address=get_client_ip(request),
    )


@router.delete("/{sale_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_sale(
    sale_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> Response:
    SaleService(db).delete_sale(
        ctx=ctx,
        sale_id=sale_id,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Adjuntos privados de venta (R2 / disco local) ---


@router.post(
    "/{sale_id}/attachments",
    response_model=SaleAttachmentRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_sale_attachment(
    sale_id: str,
    request: Request,
    kind: SaleAttachmentKind = Form(...),
    file: UploadFile = File(...),
    ctx: AuthContext = Depends(
        require_any_permission("sales:create", "sales:manage", "fulfillment:pack")
    ),
    db: Session = Depends(get_db),
) -> SaleAttachmentRead:
    """Sube un archivo privado (imagen o PDF) bajo tenants/{tenant_id}/sales/{sale_id}/{uuid}.{ext}."""
    return await SaleService(db).upload_attachment(
        ctx=ctx,
        sale_id=sale_id,
        kind=kind,
        upload=file,
        ip_address=get_client_ip(request),
    )


@router.get(
    "/{sale_id}/attachments/{attachment_id}/url",
    response_model=SaleAttachmentSignedUrlResponse,
)
def get_sale_attachment_signed_url(
    sale_id: str,
    attachment_id: str,
    response: Response,
    download: bool = Query(default=False),
    ctx: AuthContext = Depends(
        require_any_permission(
            "sales:view",
            "fulfillment:view",
            "fulfillment:print_label",
            "sales:manage",
        )
    ),
    db: Session = Depends(get_db),
) -> SaleAttachmentSignedUrlResponse:
    """Devuelve una URL firmada (Presigned URL R2 de corta vida) o ruta proxy autenticada."""
    response.headers["Cache-Control"] = "private, no-store"
    return SaleService(db).get_attachment_signed_url(
        ctx=ctx,
        sale_id=sale_id,
        attachment_id=attachment_id,
        download=download,
    )


@router.get("/{sale_id}/attachments/{attachment_id}/file")
def get_sale_attachment_file(
    sale_id: str,
    attachment_id: str,
    download: bool = Query(default=False),
    ctx: AuthContext = Depends(
        require_any_permission(
            "sales:view",
            "fulfillment:view",
            "fulfillment:print_label",
            "sales:manage",
        )
    ),
    db: Session = Depends(get_db),
):
    """Entrega autenticada por proxy del adjunto privado de venta."""
    attachment, local_path, raw_bytes = SaleService(db).get_attachment_file(
        ctx=ctx,
        sale_id=sale_id,
        attachment_id=attachment_id,
    )
    safe_name = sanitize_display_filename(attachment.original_filename)
    disposition = f'attachment; filename="{safe_name}"' if download else f'inline; filename="{safe_name}"'
    headers = {
        "Content-Disposition": disposition,
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
    }
    if local_path is not None:
        return FileResponse(
            path=local_path,
            media_type=attachment.mime_type,
            headers=headers,
        )
    return Response(
        content=raw_bytes or b"",
        media_type=attachment.mime_type,
        headers=headers,
    )


@router.delete(
    "/{sale_id}/attachments/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_sale_attachment(
    sale_id: str,
    attachment_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> Response:
    SaleService(db).delete_attachment(
        ctx=ctx,
        sale_id=sale_id,
        attachment_id=attachment_id,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
