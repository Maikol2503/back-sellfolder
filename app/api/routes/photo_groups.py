from typing import Optional

from fastapi import APIRouter, Body, Depends, File, Query, Request, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_owner, require_permission
from app.core.rate_limit import get_client_ip, rate_limit
from app.db.session import get_db
from app.schemas.catalog import (
    AIGenerateGroupResponse,
    PhotoGroupRead,
    PhotoListResponse,
    PhotoRead,
    PublishPhotoGroupRequest,
    ReorderPhotosRequest,
    TakePhotoGroupRequest,
    UpdatePhotoGroupRequest,
)
from app.services.ai_service import AIService
from app.services.catalog_service import CatalogService
from app.services.photo_service import PhotoService

router = APIRouter(prefix="/photo-groups", tags=["photo-groups"])


@router.get("/{group_id}", response_model=PhotoGroupRead)
def get_photo_group(
    group_id: str,
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> PhotoGroupRead:
    return CatalogService(db).get_photo_group(ctx, group_id)


@router.post(
    "/{group_id}/generate-ai",
    response_model=AIGenerateGroupResponse,
    dependencies=[Depends(rate_limit(limit=15, window_seconds=60, scope="ai_generate_group"))],
)
def generate_group_details_with_ai(
    group_id: str,
    ctx: AuthContext = Depends(require_permission("can_edit")),
    db: Session = Depends(get_db),
) -> AIGenerateGroupResponse:
    """
    Genera borrador de título y descripción SEO en UNA SOLA CONSULTA rápida (sin guardar en BD
    hasta que el usuario pulse Guardar detalles, y sin bucles de reintento si falla).
    """
    return AIService(db).generate_group_details(
        ctx=ctx,
        group_id=group_id,
    )


@router.patch("/{group_id}", response_model=PhotoGroupRead)
def update_photo_group(
    group_id: str,
    payload: UpdatePhotoGroupRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_edit")),
    db: Session = Depends(get_db),
) -> PhotoGroupRead:
    return CatalogService(db).update_photo_group(
        ctx=ctx,
        group_id=group_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.post("/{group_id}/take", response_model=PhotoGroupRead)
def take_photo_group(
    group_id: str,
    request: Request,
    payload: Optional[TakePhotoGroupRequest] = Body(default=None),
    ctx: AuthContext = Depends(require_permission("can_take")),
    db: Session = Depends(get_db),
) -> PhotoGroupRead:
    """Marca el check de 'cogido' de forma atómica registrando quién lo tomó y cuándo."""
    return CatalogService(db).take_photo_group(
        ctx=ctx,
        group_id=group_id,
        payload=payload or TakePhotoGroupRequest(),
        ip_address=get_client_ip(request),
    )


@router.post("/{group_id}/release", response_model=PhotoGroupRead)
def release_photo_group(
    group_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_take")),
    db: Session = Depends(get_db),
) -> PhotoGroupRead:
    """Desmarca el check de 'cogido' para dejar el grupo disponible nuevamente."""
    return CatalogService(db).release_photo_group(
        ctx=ctx,
        group_id=group_id,
        ip_address=get_client_ip(request),
    )


@router.post("/{group_id}/publish", response_model=PhotoGroupRead)
def set_photo_group_published(
    group_id: str,
    payload: PublishPhotoGroupRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_take")),
    db: Session = Depends(get_db),
) -> PhotoGroupRead:
    """Marca o desmarca un grupo apartado como ya publicado en una plataforma de venta."""
    return CatalogService(db).set_photo_group_published(
        ctx=ctx,
        group_id=group_id,
        is_published=payload.is_published,
        ip_address=get_client_ip(request),
    )


@router.get("/{group_id}/photos", response_model=PhotoListResponse)
def list_group_photos(
    group_id: str,
    only_trashed: bool = Query(default=False, description="Ver fotos en papelera del grupo"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> PhotoListResponse:
    """Lista paginada de fotos activas o en papelera de un grupo."""
    return PhotoService(db).list_photos(
        ctx=ctx,
        group_id=group_id,
        only_trashed=only_trashed,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{group_id}/photos",
    response_model=list[PhotoRead],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=30, window_seconds=60, scope="photos_upload"))],
)
async def upload_group_photos(
    group_id: str,
    request: Request,
    files: list[UploadFile] = File(..., description="Hasta 20 imágenes JPG, PNG o WEBP"),
    ctx: AuthContext = Depends(require_permission("can_create")),
    db: Session = Depends(get_db),
) -> list[PhotoRead]:
    """Valida imágenes reales, limpia metadatos EXIF/GPS y las guarda en la carpeta de la tienda."""
    return await PhotoService(db).upload_photos(
        ctx=ctx,
        group_id=group_id,
        files=files,
        ip_address=get_client_ip(request),
        
    )


@router.put("/{group_id}/photos/reorder", response_model=list[PhotoRead])
def reorder_group_photos(
    group_id: str,
    payload: ReorderPhotosRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_edit")),
    db: Session = Depends(get_db),
) -> list[PhotoRead]:
    """Reordena las fotos del grupo (la posición 1 será la portada en Vinted)."""
    return PhotoService(db).reorder_photos(
        ctx=ctx,
        group_id=group_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.get("/{group_id}/photos/trashed", response_model=PhotoListResponse)
def list_trashed_group_photos(
    group_id: str,
    limit: int = Query(default=24, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> PhotoListResponse:
    """Lista paginada de las fotos en papelera de este grupo."""
    return PhotoService(db).list_photos(
        ctx=ctx,
        group_id=group_id,
        only_trashed=True,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{group_id}/download-zip",
    dependencies=[Depends(rate_limit(limit=20, window_seconds=60, scope="photos_zip"))],
)
def download_group_zip(
    group_id: str,
    request: Request,
    include_text: bool = Query(default=True, description="Incluir info_vinted.txt con título, precio y descripción"),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> Response:
    """Descarga en un solo ZIP todas las fotos limpias del grupo + ficha de texto para Vinted."""
    zip_bytes, zip_filename = PhotoService(db).build_group_zip(
        ctx=ctx,
        group_id=group_id,
        include_text=include_text,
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


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def trash_photo_group(
    group_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> Response:
    """Envía el grupo de fotos a la papelera."""
    CatalogService(db).trash_photo_group(
        ctx=ctx,
        group_id=group_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{group_id}/restore", response_model=PhotoGroupRead)
def restore_photo_group(
    group_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> PhotoGroupRead:
    """Restaura un grupo de fotos desde la papelera."""
    return CatalogService(db).restore_photo_group(
        ctx=ctx,
        group_id=group_id,
        ip_address=get_client_ip(request),
    )


@router.delete("/{group_id}/permanent", status_code=status.HTTP_204_NO_CONTENT)
def permanent_delete_photo_group(
    group_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> Response:
    """Elimina definitivamente un grupo de fotos y sus archivos físicos (exclusivo del dueño)."""
    CatalogService(db).permanent_delete_photo_group(
        ctx=ctx,
        group_id=group_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
