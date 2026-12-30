from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import (
    AuthContext,
    require_any_permission,
    require_permission,
)
from app.core.rate_limit import get_client_ip
from app.db.session import get_db
from app.schemas.catalog import (
    BulkPhotosActionRequest,
    BulkPhotosActionResponse,
    MovePhotosRequest,
    PhotoListResponse,
    PhotoRead,
    PhotoSignedUrlResponse,
)
from app.services.photo_service import PhotoService

router = APIRouter(prefix="/photos", tags=["photos"])


@router.post("/move", response_model=list[PhotoRead])
def move_photos(
    payload: MovePhotosRequest,
    request: Request,
    ctx: AuthContext = Depends(require_any_permission("can_create", "can_edit")),
    db: Session = Depends(get_db),
) -> list[PhotoRead]:
    """Mueve fotos entre la sección de fotos sueltas y cualquier subcarpeta (grupo) de la prenda."""
    return PhotoService(db).move_photos(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.get("", response_model=PhotoListResponse)
def list_photos(
    product_id: Optional[str] = Query(default=None, max_length=36),
    folder_id: Optional[str] = Query(default=None, max_length=36),
    only_trashed: bool = Query(default=False, description="Ver papelera global o filtrada de fotos"),
    limit: int = Query(default=24, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> PhotoListResponse:
    """Galería o papelera paginada de fotos del espacio de trabajo."""
    return PhotoService(db).list_photos(
        ctx=ctx,
        product_id=product_id,
        folder_id=folder_id,
        only_trashed=only_trashed,
        limit=limit,
        offset=offset,
    )


@router.get("/{photo_id}/url", response_model=PhotoSignedUrlResponse)
def get_photo_signed_url(
    photo_id: str,
    response: Response,
    variant: Literal["thumb", "full"] = Query(
        default="thumb",
        description="Variante 'thumb' (WebP ligera) o 'full' (resolución completa)",
    ),
    download: bool = Query(default=False),
    ctx: AuthContext = Depends(require_any_permission("catalog:view", "fulfillment:view")),
    db: Session = Depends(get_db),
) -> PhotoSignedUrlResponse:
    """Devuelve una Presigned URL de corta vida (TTL 6 min) de Cloudflare R2 para la foto privada."""
    response.headers["Cache-Control"] = "private, no-store"
    return PhotoService(db).get_photo_signed_url(
        ctx=ctx,
        photo_id=photo_id,
        variant=variant,
        download=download,
    )


@router.get("/{photo_id}/file")
def get_photo_file(
    photo_id: str,
    download: bool = Query(default=False, description="true para forzar descarga, false para visualizar"),
    variant: Literal["full", "thumb"] = Query(default="full", description="Variante 'full' o miniatura WebP 'thumb'"),
    ctx: AuthContext = Depends(require_any_permission("catalog:view", "fulfillment:view")),
    db: Session = Depends(get_db),
) -> Response:
    """Sirve la foto solo a miembros autenticados de la tienda propietaria (nunca URLs públicas)."""
    payload = PhotoService(db).get_photo_file(ctx, photo_id, variant=variant)
    disposition_type = "attachment" if download else "inline"
    return Response(
        content=payload.content,
        media_type=payload.mime_type,
        headers={
            "Content-Disposition": f'{disposition_type}; filename="{payload.download_filename}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.delete("/{photo_id}", status_code=status.HTTP_204_NO_CONTENT)
def trash_photo(
    photo_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> Response:
    """Envía la foto a la papelera."""
    PhotoService(db).trash_photo(
        ctx=ctx,
        photo_id=photo_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{photo_id}/restore", response_model=PhotoRead)
def restore_photo(
    photo_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> PhotoRead:
    """Restaura la foto desde la papelera."""
    return PhotoService(db).restore_photo(
        ctx=ctx,
        photo_id=photo_id,
        ip_address=get_client_ip(request),
    )


@router.post("/bulk-restore", response_model=BulkPhotosActionResponse)
def bulk_restore_photos(
    payload: BulkPhotosActionRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> BulkPhotosActionResponse:
    """Restaura una o varias fotos seleccionadas (reviviendo su producto/grupo si estaba eliminado)."""
    return PhotoService(db).bulk_restore_photos(
        ctx=ctx,
        photo_ids=payload.photo_ids,
        ip_address=get_client_ip(request),
    )


@router.post("/bulk-permanent-delete", response_model=BulkPhotosActionResponse)
def bulk_permanent_delete_photos(
    payload: BulkPhotosActionRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> BulkPhotosActionResponse:
    """Elimina definitivamente de MySQL y Cloudflare R2 varias fotos seleccionadas (requiere permiso de eliminar)."""
    return PhotoService(db).bulk_permanent_delete_photos(
        ctx=ctx,
        photo_ids=payload.photo_ids,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )


@router.delete("/trash/empty", response_model=BulkPhotosActionResponse)
def empty_photo_trash(
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> BulkPhotosActionResponse:
    """Vacía por completo la papelera de la tienda en MySQL y Cloudflare R2 (requiere permiso de eliminar)."""
    return PhotoService(db).empty_trash(
        ctx=ctx,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )


@router.delete("/{photo_id}/permanent", status_code=status.HTTP_204_NO_CONTENT)
def permanent_delete_photo(
    photo_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> Response:
    """Elimina definitivamente la foto de MySQL y Cloudflare R2 (requiere permiso de eliminar)."""
    PhotoService(db).permanent_delete_photo(
        ctx=ctx,
        photo_id=photo_id,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
