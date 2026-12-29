from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_any_permission, require_permission
from app.core.rate_limit import get_client_ip
from app.db.session import get_db
from app.modules.sales.masters_schemas import (
    TenantCarrierCreate,
    TenantCarrierListResponse,
    TenantCarrierRead,
    TenantCarrierUpdate,
    TenantMarketplaceCreate,
    TenantMarketplaceListResponse,
    TenantMarketplaceRead,
    TenantMarketplaceUpdate,
)
from app.modules.sales.masters_service import CommerceMastersService

marketplaces_router = APIRouter(prefix="/marketplaces", tags=["marketplaces"])
carriers_router = APIRouter(prefix="/carriers", tags=["carriers"])


# --- Marketplaces ---


@marketplaces_router.get("", response_model=TenantMarketplaceListResponse)
def list_marketplaces(
    only_active: bool = Query(default=False),
    ctx: AuthContext = Depends(
        require_any_permission("sales:view", "fulfillment:view", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> TenantMarketplaceListResponse:
    """Lista los marketplaces/canales de venta configurados en el espacio actual."""
    return CommerceMastersService(db).list_marketplaces(ctx=ctx, only_active=only_active)


@marketplaces_router.post(
    "",
    response_model=TenantMarketplaceRead,
    status_code=status.HTTP_201_CREATED,
)
def create_marketplace(
    payload: TenantMarketplaceCreate,
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> TenantMarketplaceRead:
    return CommerceMastersService(db).create_marketplace(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@marketplaces_router.post(
    "/seed-defaults",
    response_model=TenantMarketplaceListResponse,
)
def seed_default_marketplaces(
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> TenantMarketplaceListResponse:
    """Crea de forma idempotente los marketplaces habituales de la tienda."""
    return CommerceMastersService(db).seed_default_marketplaces(
        ctx=ctx,
        ip_address=get_client_ip(request),
    )


@marketplaces_router.patch("/{marketplace_id}", response_model=TenantMarketplaceRead)
def update_marketplace(
    marketplace_id: str,
    payload: TenantMarketplaceUpdate,
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> TenantMarketplaceRead:
    return CommerceMastersService(db).update_marketplace(
        ctx=ctx,
        marketplace_id=marketplace_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@marketplaces_router.delete(
    "/{marketplace_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_marketplace(
    marketplace_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> Response:
    CommerceMastersService(db).delete_marketplace(
        ctx=ctx,
        marketplace_id=marketplace_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Carriers ---


@carriers_router.get("", response_model=TenantCarrierListResponse)
def list_carriers(
    only_active: bool = Query(default=False),
    ctx: AuthContext = Depends(
        require_any_permission("fulfillment:view", "sales:view", "sales:manage")
    ),
    db: Session = Depends(get_db),
) -> TenantCarrierListResponse:
    """Lista los transportistas configurados en el espacio actual."""
    return CommerceMastersService(db).list_carriers(ctx=ctx, only_active=only_active)


@carriers_router.post(
    "",
    response_model=TenantCarrierRead,
    status_code=status.HTTP_201_CREATED,
)
def create_carrier(
    payload: TenantCarrierCreate,
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> TenantCarrierRead:
    return CommerceMastersService(db).create_carrier(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@carriers_router.post(
    "/seed-defaults",
    response_model=TenantCarrierListResponse,
)
def seed_default_carriers(
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> TenantCarrierListResponse:
    """Crea de forma idempotente los transportistas habituales de la tienda."""
    return CommerceMastersService(db).seed_default_carriers(
        ctx=ctx,
        ip_address=get_client_ip(request),
    )


@carriers_router.patch("/{carrier_id}", response_model=TenantCarrierRead)
def update_carrier(
    carrier_id: str,
    payload: TenantCarrierUpdate,
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> TenantCarrierRead:
    return CommerceMastersService(db).update_carrier(
        ctx=ctx,
        carrier_id=carrier_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@carriers_router.delete(
    "/{carrier_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_carrier(
    carrier_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_permission("sales:manage")),
    db: Session = Depends(get_db),
) -> Response:
    CommerceMastersService(db).delete_carrier(
        ctx=ctx,
        carrier_id=carrier_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
