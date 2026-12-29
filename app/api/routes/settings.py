from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Request, UploadFile
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_owner
from app.core.rate_limit import get_client_ip
from app.db.session import get_db
from app.schemas.settings import (
    DeleteWorkspaceResponse,
    ImageOptimizationTestResponse,
    ImageOutputFormat,
    TenantSettingsRead,
    UpdateTenantSettingsRequest,
)
from app.services.settings_service import SettingsService

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=TenantSettingsRead)
def get_tenant_settings(
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> TenantSettingsRead:
    """Obtiene la configuración actual de la tienda (exclusivo del dueño)."""
    return SettingsService(db).get_settings(ctx)


@router.patch("", response_model=TenantSettingsRead)
def update_tenant_settings(
    payload: UpdateTenantSettingsRequest,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> TenantSettingsRead:
    """Actualiza los parámetros de optimización de fotos y ajustes de tienda."""
    return SettingsService(db).update_settings(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.post("/test-image", response_model=ImageOptimizationTestResponse)
async def test_image_optimization(
    file: UploadFile = File(...),
    enabled: bool = Form(default=True),
    max_dimension_px: int = Form(default=1080),
    quality: int = Form(default=76),
    output_format: ImageOutputFormat = Form(default="jpeg"),
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> ImageOptimizationTestResponse:
    """Simula en memoria la optimización con una foto real sin guardarla en R2 ni en MySQL."""
    if max_dimension_px != 0 and (max_dimension_px < 800 or max_dimension_px > 6000):
        max_dimension_px = 1080
    quality = max(55, min(98, quality))
    return await SettingsService(db).test_image_optimization(
        upload=file,
        enabled=enabled,
        max_dimension_px=max_dimension_px,
        quality=quality,
        output_format=output_format,
    )


@router.delete("/workspace", response_model=DeleteWorkspaceResponse)
def delete_workspace(
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> DeleteWorkspaceResponse:
    """Elimina definitivamente el espacio actual, todas sus fotos en R2, productos y conexiones."""
    return SettingsService(db).delete_workspace(
        ctx=ctx,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
        background_tasks=background_tasks,
    )
