from typing import Optional

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_context, require_owner, require_permission
from app.core.rate_limit import get_client_ip, rate_limit
from app.db.session import get_db
from app.schemas.catalog import (
    CreateGarmentRequest,
    CreatePhotoGroupRequest,
    GarmentDetailRead,
    GarmentListResponse,
    GarmentStatus,
    PhotoGroupListResponse,
    PhotoGroupRead,
    PhotoRead,
    UpdateGarmentRequest,
    UpdateGarmentStatusRequest,
)
from app.services.catalog_service import CatalogService
from app.services.photo_service import PhotoService

router = APIRouter(prefix="/garments", tags=["garments"])


@router.get("", response_model=GarmentListResponse)
def list_garments(
    q: Optional[str] = Query(default=None, max_length=100, description="Buscar por código (ej. 1234), nombre, marca o talla"),
    status_filter: Optional[GarmentStatus] = Query(default=None, alias="status"),
    has_available_groups: Optional[bool] = Query(default=None, description="Filtrar productos con grupos libres sin coger"),
    taken_by_user_id: Optional[str] = Query(default=None, max_length=36, description="Filtrar productos cogidos por un usuario ('me' o user_id)"),
    is_published: Optional[bool] = Query(default=None, description="Filtrar grupos apartados pendientes de publicar (false) o ya publicados (true)"),
    only_trashed: bool = Query(default=False, description="Ver productos en la papelera"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> GarmentListResponse:
    resolved_taken_by = ctx.user.id if taken_by_user_id == "me" else taken_by_user_id
    return CatalogService(db).list_garments(
        ctx=ctx,
        q=q,
        status_filter=status_filter,
        has_available_groups=has_available_groups,
        taken_by_user_id=resolved_taken_by,
        is_published=is_published,
        only_trashed=only_trashed,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=GarmentDetailRead, status_code=status.HTTP_201_CREATED)
def create_garment(
    payload: CreateGarmentRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_create")),
    db: Session = Depends(get_db),
) -> GarmentDetailRead:
    return CatalogService(db).create_garment(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.get("/{garment_id}", response_model=GarmentDetailRead)
def get_garment(
    garment_id: str,
    include_trashed_groups: bool = Query(default=False),
    groups_limit: int = Query(default=20, ge=1, le=100),
    groups_offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> GarmentDetailRead:
    return CatalogService(db).get_garment(
        ctx=ctx,
        garment_id=garment_id,
        include_trashed_groups=include_trashed_groups,
        groups_limit=groups_limit,
        groups_offset=groups_offset,
    )


@router.get("/{garment_id}/groups", response_model=PhotoGroupListResponse)
def list_garment_photo_groups(
    garment_id: str,
    is_taken: Optional[bool] = Query(default=None, description="Filtrar grupos libres (false) o cogidos (true)"),
    only_trashed: bool = Query(default=False, description="Ver grupos en la papelera"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> PhotoGroupListResponse:
    """Lista paginada de los grupos de fotos de una prenda."""
    return CatalogService(db).list_photo_groups_for_garment(
        ctx=ctx,
        garment_id=garment_id,
        is_taken=is_taken,
        only_trashed=only_trashed,
        limit=limit,
        offset=offset,
    )


@router.post("/{garment_id}/status", response_model=GarmentDetailRead)
def update_garment_status(
    garment_id: str,
    payload: UpdateGarmentStatusRequest,
    request: Request,
    ctx: AuthContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> GarmentDetailRead:
    """Permite a empleados con permiso de apartar (`can_take`) o editar marcar como vendido/disponible."""
    return CatalogService(db).update_garment_status(
        ctx=ctx,
        garment_id=garment_id,
        next_status=payload.status,
        ip_address=get_client_ip(request),
    )


@router.patch("/{garment_id}", response_model=GarmentDetailRead)
def update_garment(
    garment_id: str,
    payload: UpdateGarmentRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_edit")),
    db: Session = Depends(get_db),
) -> GarmentDetailRead:
    return CatalogService(db).update_garment(
        ctx=ctx,
        garment_id=garment_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.delete("/{garment_id}", status_code=status.HTTP_204_NO_CONTENT)
def trash_garment(
    garment_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> Response:
    """Envía la prenda a la papelera (borrado suave recuperable)."""
    CatalogService(db).trash_garment(
        ctx=ctx,
        garment_id=garment_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{garment_id}/restore", response_model=GarmentDetailRead)
def restore_garment(
    garment_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> GarmentDetailRead:
    """Restaura una prenda desde la papelera."""
    return CatalogService(db).restore_garment(
        ctx=ctx,
        garment_id=garment_id,
        ip_address=get_client_ip(request),
    )


@router.delete("/{garment_id}/permanent", status_code=status.HTTP_204_NO_CONTENT)
def permanent_delete_garment(
    garment_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> Response:
    """Eliminación definitiva de la base de datos y Cloudflare R2 (exclusivo del dueño)."""
    CatalogService(db).permanent_delete_garment(
        ctx=ctx,
        garment_id=garment_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{garment_id}/photos",
    response_model=list[PhotoRead],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=30, window_seconds=60, scope="photos_upload"))],
)
async def upload_garment_loose_photos(
    garment_id: str,
    request: Request,
    files: list[UploadFile] = File(..., description="Fotos sueltas directamente en la carpeta de la prenda"),
    ctx: AuthContext = Depends(require_permission("can_create")),
    db: Session = Depends(get_db),
) -> list[PhotoRead]:
    """Sube fotos sueltas directamente a la carpeta de la prenda (sin obligar a crear grupos)."""
    return await PhotoService(db).upload_loose_photos(
        ctx=ctx,
        garment_id=garment_id,
        files=files,
        ip_address=get_client_ip(request),
    )


@router.get(
    "/{garment_id}/download-zip",
    dependencies=[Depends(rate_limit(limit=20, window_seconds=60, scope="photos_zip"))],
)
def download_garment_loose_zip(
    garment_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> Response:
    """Descarga en ZIP todas las fotos sueltas de la carpeta de la prenda."""
    zip_bytes, zip_filename = PhotoService(db).build_garment_loose_zip(
        ctx=ctx,
        garment_id=garment_id,
        ip_address=get_client_ip(request),
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{zip_filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.post(
    "/{garment_id}/groups",
    response_model=PhotoGroupRead,
    status_code=status.HTTP_201_CREATED,
)
def create_photo_group(
    garment_id: str,
    payload: CreatePhotoGroupRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_create")),
    db: Session = Depends(get_db),
) -> PhotoGroupRead:
    """Crea una nueva colección/grupo de fotos con título, descripción y precio únicos para resubida."""
    return CatalogService(db).create_photo_group(
        ctx=ctx,
        garment_id=garment_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )
