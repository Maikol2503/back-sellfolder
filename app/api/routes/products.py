from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Query, Request, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_context, require_owner, require_permission
from app.core.rate_limit import get_client_ip, rate_limit
from app.db.session import get_db
from app.schemas.attribute import (
    ProductAttributesBulkUpdateRequest,
    ProductAttributeValueRead,
)
from app.schemas.catalog import (
    CreateFolderRequest,
    CreateProductRequest,
    FolderListResponse,
    FolderRead,
    PhotoRead,
    ProductDetailRead,
    ProductListResponse,
    ProductStatus,
    UpdateProductRequest,
    UpdateProductStatusRequest,
)
from app.services.attribute_service import AttributeService
from app.services.catalog_service import CatalogService
from app.services.photo_service import PhotoService

router = APIRouter(prefix="/products", tags=["products"])


@router.get("", response_model=ProductListResponse)
def list_products(
    q: Optional[str] = Query(default=None, max_length=100, description="Buscar por código (ej. 1234), nombre, marca o talla"),
    status_filter: Optional[ProductStatus] = Query(default=None, alias="status"),
    has_available_folders: Optional[bool] = Query(default=None, description="Filtrar productos con carpetas libres sin apartar"),
    taken_by_user_id: Optional[str] = Query(default=None, max_length=36, description="Filtrar productos apartados por un usuario ('me' o user_id)"),
    is_published: Optional[bool] = Query(default=None, description="Filtrar carpetas apartadas pendientes de publicar (false) o ya publicadas (true)"),
    only_trashed: bool = Query(default=False, description="Ver productos en la papelera"),
    attr: Optional[list[str]] = Query(
        default=None,
        description="Filtrar por atributos dinámicos ('codigo:valor' o 'codigo:gte:16')",
    ),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    cursor: Optional[str] = Query(default=None, description="Cursor opaco de keyset pagination"),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> ProductListResponse:
    resolved_taken_by = ctx.user.id if taken_by_user_id == "me" else taken_by_user_id
    return CatalogService(db).list_products(
        ctx=ctx,
        q=q,
        status_filter=status_filter,
        has_available_folders=has_available_folders,
        taken_by_user_id=resolved_taken_by,
        is_published=is_published,
        only_trashed=only_trashed,
        attrs=attr,
        limit=limit,
        offset=offset,
        cursor=cursor,
    )


@router.post("", response_model=ProductDetailRead, status_code=status.HTTP_201_CREATED)
def create_product(
    payload: CreateProductRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_create")),
    db: Session = Depends(get_db),
) -> ProductDetailRead:
    return CatalogService(db).create_product(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.get("/{product_id}", response_model=ProductDetailRead)
def get_product(
    product_id: str,
    include_trashed_folders: bool = Query(default=False),
    folders_limit: int = Query(default=20, ge=1, le=100),
    folders_offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> ProductDetailRead:
    return CatalogService(db).get_product(
        ctx=ctx,
        product_id=product_id,
        include_trashed_folders=include_trashed_folders,
        folders_limit=folders_limit,
        folders_offset=folders_offset,
    )


@router.get("/{product_id}/folders", response_model=FolderListResponse)
def list_product_folders(
    product_id: str,
    is_taken: Optional[bool] = Query(default=None, description="Filtrar carpetas libres (false) o apartadas (true)"),
    only_trashed: bool = Query(default=False, description="Ver carpetas en la papelera"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> FolderListResponse:
    return CatalogService(db).list_folders_for_product(
        ctx=ctx,
        product_id=product_id,
        is_taken=is_taken,
        only_trashed=only_trashed,
        limit=limit,
        offset=offset,
    )


@router.post("/{product_id}/status", response_model=ProductDetailRead)
def update_product_status(
    product_id: str,
    payload: UpdateProductStatusRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> ProductDetailRead:
    return CatalogService(db).update_product_status(
        ctx=ctx,
        product_id=product_id,
        next_status=payload.status,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )


@router.patch("/{product_id}", response_model=ProductDetailRead)
def update_product(
    product_id: str,
    payload: UpdateProductRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("can_edit")),
    db: Session = Depends(get_db),
) -> ProductDetailRead:
    return CatalogService(db).update_product(
        ctx=ctx,
        product_id=product_id,
        payload=payload,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )


@router.delete("/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def trash_product(
    product_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> Response:
    CatalogService(db).trash_product(
        ctx=ctx,
        product_id=product_id,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{product_id}/restore", response_model=ProductDetailRead)
def restore_product(
    product_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_delete")),
    db: Session = Depends(get_db),
) -> ProductDetailRead:
    return CatalogService(db).restore_product(
        ctx=ctx,
        product_id=product_id,
        ip_address=get_client_ip(request),
    )


@router.delete("/{product_id}/permanent", status_code=status.HTTP_204_NO_CONTENT)
def permanent_delete_product(
    product_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> Response:
    CatalogService(db).permanent_delete_product(
        ctx=ctx,
        product_id=product_id,
        ip_address=get_client_ip(request),
        background_tasks=background_tasks,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{product_id}/photos",
    response_model=list[PhotoRead],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=30, window_seconds=60, scope="photos_upload"))],
)
async def upload_product_loose_photos(
    product_id: str,
    request: Request,
    files: list[UploadFile] = File(..., description="Fotos sueltas directamente en el producto"),
    ctx: AuthContext = Depends(require_permission("can_create")),
    db: Session = Depends(get_db),
) -> list[PhotoRead]:
    return await PhotoService(db).upload_loose_photos(
        ctx=ctx,
        product_id=product_id,
        files=files,
        ip_address=get_client_ip(request),
    )


@router.get(
    "/{product_id}/download-zip",
    dependencies=[Depends(rate_limit(limit=20, window_seconds=60, scope="photos_zip"))],
)
def download_product_loose_zip(
    product_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_view")),
    db: Session = Depends(get_db),
) -> Response:
    zip_bytes, zip_filename = PhotoService(db).build_product_loose_zip(
        ctx=ctx,
        product_id=product_id,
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
    "/{product_id}/folders",
    response_model=FolderRead,
    status_code=status.HTTP_201_CREATED,
)
def create_folder(
    product_id: str,
    payload: CreateFolderRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("can_create")),
    db: Session = Depends(get_db),
) -> FolderRead:
    return CatalogService(db).create_folder(
        ctx=ctx,
        product_id=product_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.get("/{product_id}/attributes", response_model=list[ProductAttributeValueRead])
def list_product_attributes(
    product_id: str,
    ctx: AuthContext = Depends(require_permission("catalog:view")),
    db: Session = Depends(get_db),
) -> list[ProductAttributeValueRead]:
    """Devuelve los valores de atributos dinámicos asignados al producto."""
    return AttributeService(db).list_product_values(ctx=ctx, product_id=product_id)


@router.put("/{product_id}/attributes", response_model=list[ProductAttributeValueRead])
def set_product_attributes(
    product_id: str,
    payload: ProductAttributesBulkUpdateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_permission("catalog:edit")),
    db: Session = Depends(get_db),
) -> list[ProductAttributeValueRead]:
    """Asigna o actualiza atributos dinámicos tipados de un producto."""
    return AttributeService(db).set_product_values(
        ctx=ctx,
        product_id=product_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )
