from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import AuthContext, require_any_permission, require_owner, require_permission
from app.core.rate_limit import get_client_ip, rate_limit
from app.db.session import get_db
from app.schemas.catalog import (
    AIGenerateFolderRequest,
    AIGenerateFolderResponse,
    FolderRead,
    PhotoListResponse,
    PhotoRead,
    PublishFolderRequest,
    ReorderPhotosRequest,
    TakeFolderRequest,
    UpdateFolderRequest,
)
from app.services.ai_service import AIService, MAX_AI_PHOTOS_PER_REQUEST
from app.services.catalog_service import CatalogService
from app.services.photo_service import PhotoService

router = APIRouter(prefix="/folders", tags=["folders"])


@router.post(
    "/generate-ai-preview",
    response_model=AIGenerateFolderResponse,
    dependencies=[Depends(rate_limit(limit=15, window_seconds=60, scope="ai_generate_folder"))],
)
async def generate_folder_details_preview_with_ai(
    files: list[UploadFile] = File(...),
    brand: Optional[str] = Form(default=None),
    size: Optional[str] = Form(default=None),
    product_id: Optional[str] = Form(default=None),
    folder_id: Optional[str] = Form(default=None),
    extra_instructions: Optional[str] = Form(default=None),
    template_id: Optional[str] = Form(default=None),
    ctx: AuthContext = Depends(require_permission("can_edit")),
    db: Session = Depends(get_db),
) -> AIGenerateFolderResponse:
    raw_loaded: list[tuple[bytes, str]] = []
    for up in files[:MAX_AI_PHOTOS_PER_REQUEST]:
        content = await up.read()
        if not content:
            continue
        mime = (up.content_type or "image/jpeg").lower()
        if mime not in {"image/jpeg", "image/png", "image/webp"}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Solo se admiten fotos JPG, PNG o WEBP para generar con IA.",
            )
        raw_loaded.append((content, mime))

    return await run_in_threadpool(
        AIService(db).generate_preview_from_uploads,
        ctx=ctx,
        raw_loaded_photos=raw_loaded,
        brand_hint=brand,
        size_hint=size,
        product_id=product_id,
        folder_id=folder_id,
        extra_instructions=extra_instructions,
        template_id=template_id,
    )


@router.get("/{folder_id}", response_model=FolderRead)
def get_folder(
    folder_id: str,
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> FolderRead:
    return CatalogService(db).get_folder(ctx, folder_id)


@router.post(
    "/{folder_id}/generate-ai",
    response_model=AIGenerateFolderResponse,
    dependencies=[Depends(rate_limit(limit=15, window_seconds=60, scope="ai_generate_folder"))],
)
def generate_folder_details_with_ai(
    folder_id: str,
    payload: Optional[AIGenerateFolderRequest] = Body(default=None),
    ctx: AuthContext = Depends(require_permission("can_edit")),
    db: Session = Depends(get_db),
) -> AIGenerateFolderResponse:
    return AIService(db).generate_folder_details(
        ctx=ctx,
        folder_id=folder_id,
        extra_instructions=payload.extra_instructions if payload else None,
        template_id=payload.template_id if payload else None,
    )


@router.patch("/{folder_id}", response_model=FolderRead)
def update_folder(
    folder_id: str,
    payload: UpdateFolderRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_edit")),
    db: Session = Depends(get_db),
) -> FolderRead:
    return CatalogService(db).update_folder(
        ctx=ctx,
        folder_id=folder_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.post("/{folder_id}/take", response_model=FolderRead)
def take_folder(
    folder_id: str,
    request: Request,
    payload: Optional[TakeFolderRequest] = Body(default=None),
    ctx: AuthContext = Depends(require_permission("can_take")),
    db: Session = Depends(get_db),
) -> FolderRead:
    return CatalogService(db).take_folder(
        ctx=ctx,
        folder_id=folder_id,
        payload=payload or TakeFolderRequest(),
        ip_address=get_client_ip(request),
    )


@router.post("/{folder_id}/release", response_model=FolderRead)
def release_folder(
    folder_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_take")),
    db: Session = Depends(get_db),
) -> FolderRead:
    return CatalogService(db).release_folder(
        ctx=ctx,
        folder_id=folder_id,
        ip_address=get_client_ip(request),
    )


@router.post("/{folder_id}/publish", response_model=FolderRead)
def set_folder_published(
    folder_id: str,
    payload: PublishFolderRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_take")),
    db: Session = Depends(get_db),
) -> FolderRead:
    return CatalogService(db).set_folder_published(
        ctx=ctx,
        folder_id=folder_id,
        is_published=payload.is_published,
        ip_address=get_client_ip(request),
    )


@router.get("/{folder_id}/photos", response_model=PhotoListResponse)
def list_folder_photos(
    folder_id: str,
    only_trashed: bool = Query(default=False, description="Ver fotos en papelera de la carpeta"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> PhotoListResponse:
    return PhotoService(db).list_photos(
        ctx=ctx,
        folder_id=folder_id,
        only_trashed=only_trashed,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{folder_id}/photos",
    response_model=list[PhotoRead],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=30, window_seconds=60, scope="photos_upload"))],
)
async def upload_folder_photos(
    folder_id: str,
    request: Request,
    files: list[UploadFile] = File(..., description="Hasta 20 imágenes JPG, PNG o WEBP"),
    ctx: AuthContext = Depends(require_permission("can_create")),
    db: Session = Depends(get_db),
) -> list[PhotoRead]:
    return await PhotoService(db).upload_photos(
        ctx=ctx,
        folder_id=folder_id,
        files=files,
        ip_address=get_client_ip(request),
    )


@router.put("/{folder_id}/photos/reorder", response_model=list[PhotoRead])
def reorder_folder_photos(
    folder_id: str,
    payload: ReorderPhotosRequest,
    request: Request,
    ctx: AuthContext = Depends(require_any_permission("can_create", "can_edit")),
    db: Session = Depends(get_db),
) -> list[PhotoRead]:
    return PhotoService(db).reorder_photos(
        ctx=ctx,
        folder_id=folder_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.get("/{folder_id}/photos/trashed", response_model=PhotoListResponse)
def list_trashed_folder_photos(
    folder_id: str,
    limit: int = Query(default=24, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> PhotoListResponse:
    return PhotoService(db).list_photos(
        ctx=ctx,
        folder_id=folder_id,
        only_trashed=True,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{folder_id}/download-zip",
    dependencies=[Depends(rate_limit(limit=20, window_seconds=60, scope="photos_zip"))],
)
def download_folder_zip(
    folder_id: str,
    request: Request,
    include_text: bool = Query(default=True, description="Incluir info_producto.txt con título, precio y descripción"),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> Response:
    zip_bytes, zip_filename = PhotoService(db).build_folder_zip(
        ctx=ctx,
        folder_id=folder_id,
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


@router.delete("/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
def trash_folder(
    folder_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> Response:
    CatalogService(db).trash_folder(
        ctx=ctx,
        folder_id=folder_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{folder_id}/restore", response_model=FolderRead)
def restore_folder(
    folder_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> FolderRead:
    return CatalogService(db).restore_folder(
        ctx=ctx,
        folder_id=folder_id,
        ip_address=get_client_ip(request),
    )


@router.delete("/{folder_id}/permanent", status_code=status.HTTP_204_NO_CONTENT)
def permanent_delete_folder(
    folder_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> Response:
    CatalogService(db).permanent_delete_folder(
        ctx=ctx,
        folder_id=folder_id,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
