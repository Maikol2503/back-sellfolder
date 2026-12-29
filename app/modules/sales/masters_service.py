from decimal import Decimal
import re
from typing import Optional
import unicodedata
from urllib.parse import quote

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.modules.audit.repository import AuditRepository
from app.modules.sales.masters_repository import (
    TenantCarrierRepository,
    TenantMarketplaceRepository,
)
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

DEFAULT_MARKETPLACE_PRESETS: tuple[dict[str, object], ...] = (
    {
        "name": "Vinted",
        "code": "vinted",
        "color_hex": "#09B1BA",
        "default_commission_pct": Decimal("0.00"),
    },
    {
        "name": "Wallapop",
        "code": "wallapop",
        "color_hex": "#13C1AC",
        "default_commission_pct": Decimal("0.00"),
    },
    {
        "name": "Milanuncios",
        "code": "milanuncios",
        "color_hex": "#00A859",
        "default_commission_pct": Decimal("0.00"),
    },
    {
        "name": "Vestiaire Collective",
        "code": "vestiaire",
        "color_hex": "#111827",
        "default_commission_pct": Decimal("12.00"),
    },
    {
        "name": "Instagram",
        "code": "instagram",
        "color_hex": "#E1306C",
        "default_commission_pct": Decimal("0.00"),
    },
    {
        "name": "Tienda física",
        "code": "tienda_fisica",
        "color_hex": "#4B5563",
        "default_commission_pct": Decimal("0.00"),
    },
)

DEFAULT_CARRIER_PRESETS: tuple[dict[str, object], ...] = (
    {
        "name": "InPost",
        "code": "inpost",
        "tracking_url_template": "https://inpost.es/seguimiento-envios?number={tracking_number}",
    },
    {
        "name": "Correos",
        "code": "correos",
        "tracking_url_template": "https://www.correos.es/es/es/herramientas/localizador/envios/detalle?tracking-number={tracking_number}",
    },
    {
        "name": "SEUR",
        "code": "seur",
        "tracking_url_template": "https://www.seur.com/livetracking/?segOnlineIdentificador={tracking_number}",
    },
    {
        "name": "GLS",
        "code": "gls",
        "tracking_url_template": "https://www.gls-spain.es/es/ayuda/seguimiento-envio/?match={tracking_number}",
    },
    {
        "name": "Mondial Relay",
        "code": "mondial_relay",
        "tracking_url_template": "https://www.mondialrelay.es/seguimiento-de-envio/?numeroExpedition={tracking_number}",
    },
)


def slugify_master_code(name: str, fallback: str = "item") -> str:
    """Genera un código estable lowercase [a-z0-9_] a partir del nombre."""
    normalized = unicodedata.normalize("NFKD", name or "")
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_only).strip("_")
    if not slug:
        slug = fallback
    return slug[:64]


def build_tracking_url(
    template: Optional[str],
    tracking_number: Optional[str],
) -> Optional[str]:
    """Construye la URL de seguimiento escapando el número de tracking."""
    if not template or not tracking_number:
        return None
    cleaned_tpl = template.strip()
    cleaned_num = tracking_number.strip()
    if not cleaned_tpl or not cleaned_num:
        return None
    encoded = quote(cleaned_num, safe="")
    if "{tracking_number}" in cleaned_tpl:
        return cleaned_tpl.replace("{tracking_number}", encoded)
    return f"{cleaned_tpl}{encoded}"


class CommerceMastersService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.marketplaces = TenantMarketplaceRepository(db)
        self.carriers = TenantCarrierRepository(db)
        self.audit = AuditRepository(db)

    # --- Marketplaces ---

    def list_marketplaces(
        self,
        ctx: AuthContext,
        only_active: bool = False,
    ) -> TenantMarketplaceListResponse:
        rows = self.marketplaces.list_for_tenant(ctx.tenant.id, only_active=only_active)
        return TenantMarketplaceListResponse(
            items=[TenantMarketplaceRead.model_validate(r) for r in rows],
            total=len(rows),
        )

    def create_marketplace(
        self,
        ctx: AuthContext,
        payload: TenantMarketplaceCreate,
        ip_address: Optional[str] = None,
    ) -> TenantMarketplaceRead:
        code = payload.code or slugify_master_code(payload.name, fallback="marketplace")
        if self.marketplaces.get_by_code(ctx.tenant.id, code) is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ya existe un marketplace con el código '{code}' en este espacio.",
            )
        try:
            row = self.marketplaces.create(
                tenant_id=ctx.tenant.id,
                name=payload.name,
                code=code,
                color_hex=payload.color_hex,
                default_commission_pct=payload.default_commission_pct,
                is_active=payload.is_active,
            )
            self.audit.log(
                action="MARKETPLACE_CREATED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="tenant_marketplace",
                entity_id=row.id,
                details={
                    "name": row.name,
                    "code": row.code,
                    "color_hex": row.color_hex,
                    "default_commission_pct": str(row.default_commission_pct),
                    "is_active": row.is_active,
                },
                ip_address=ip_address,
            )
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ya existe un marketplace con el código '{code}' en este espacio.",
            )
        self.db.refresh(row)
        return TenantMarketplaceRead.model_validate(row)

    def update_marketplace(
        self,
        ctx: AuthContext,
        marketplace_id: str,
        payload: TenantMarketplaceUpdate,
        ip_address: Optional[str] = None,
    ) -> TenantMarketplaceRead:
        row = self.marketplaces.get_by_id(ctx.tenant.id, marketplace_id)
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Marketplace no encontrado en este espacio.",
            )

        fields_set = payload.model_fields_set
        if "code" in fields_set and payload.code is not None and payload.code != row.code:
            existing = self.marketplaces.get_by_code(ctx.tenant.id, payload.code)
            if existing is not None and existing.id != row.id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Ya existe un marketplace con el código '{payload.code}' en este espacio.",
                )
            row.code = payload.code

        if "name" in fields_set and payload.name is not None:
            row.name = payload.name
        if "color_hex" in fields_set:
            row.color_hex = payload.color_hex
        if "default_commission_pct" in fields_set and payload.default_commission_pct is not None:
            row.default_commission_pct = payload.default_commission_pct
        if "is_active" in fields_set and payload.is_active is not None:
            row.is_active = payload.is_active

        try:
            self.audit.log(
                action="MARKETPLACE_UPDATED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="tenant_marketplace",
                entity_id=row.id,
                details={
                    "name": row.name,
                    "code": row.code,
                    "color_hex": row.color_hex,
                    "default_commission_pct": str(row.default_commission_pct),
                    "is_active": row.is_active,
                },
                ip_address=ip_address,
            )
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="El código de marketplace ya está en uso en este espacio.",
            )
        self.db.refresh(row)
        return TenantMarketplaceRead.model_validate(row)

    def delete_marketplace(
        self,
        ctx: AuthContext,
        marketplace_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        row = self.marketplaces.get_by_id(ctx.tenant.id, marketplace_id)
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Marketplace no encontrado en este espacio.",
            )
        name = row.name
        code = row.code
        self.db.delete(row)
        self.audit.log(
            action="MARKETPLACE_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="tenant_marketplace",
            entity_id=marketplace_id,
            details={"name": name, "code": code},
            ip_address=ip_address,
        )
        self.db.commit()

    def seed_default_marketplaces(
        self,
        ctx: AuthContext,
        ip_address: Optional[str] = None,
    ) -> TenantMarketplaceListResponse:
        """Inserta los canales habituales que aún no existan por código en la tienda."""
        existing_codes = {
            r.code for r in self.marketplaces.list_for_tenant(ctx.tenant.id, only_active=False)
        }
        created_codes: list[str] = []
        for preset in DEFAULT_MARKETPLACE_PRESETS:
            code = str(preset["code"])
            if code in existing_codes:
                continue
            self.marketplaces.create(
                tenant_id=ctx.tenant.id,
                name=str(preset["name"]),
                code=code,
                color_hex=str(preset["color_hex"]) if preset.get("color_hex") else None,
                default_commission_pct=preset["default_commission_pct"],  # type: ignore[arg-type]
                is_active=True,
            )
            created_codes.append(code)
        if created_codes:
            self.audit.log(
                action="MARKETPLACE_DEFAULTS_SEEDED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="tenant_marketplace",
                entity_id=ctx.tenant.id,
                details={"created_count": len(created_codes)},
                ip_address=ip_address,
            )
            self.db.commit()
        return self.list_marketplaces(ctx=ctx, only_active=False)

    # --- Carriers ---

    def list_carriers(
        self,
        ctx: AuthContext,
        only_active: bool = False,
    ) -> TenantCarrierListResponse:
        rows = self.carriers.list_for_tenant(ctx.tenant.id, only_active=only_active)
        return TenantCarrierListResponse(
            items=[TenantCarrierRead.model_validate(r) for r in rows],
            total=len(rows),
        )

    def create_carrier(
        self,
        ctx: AuthContext,
        payload: TenantCarrierCreate,
        ip_address: Optional[str] = None,
    ) -> TenantCarrierRead:
        code = payload.code or slugify_master_code(payload.name, fallback="carrier")
        if self.carriers.get_by_code(ctx.tenant.id, code) is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ya existe un transportista con el código '{code}' en este espacio.",
            )
        try:
            row = self.carriers.create(
                tenant_id=ctx.tenant.id,
                name=payload.name,
                code=code,
                tracking_url_template=payload.tracking_url_template,
                is_active=payload.is_active,
            )
            self.audit.log(
                action="CARRIER_CREATED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="tenant_carrier",
                entity_id=row.id,
                details={
                    "name": row.name,
                    "code": row.code,
                    "has_tracking_template": row.tracking_url_template is not None,
                    "is_active": row.is_active,
                },
                ip_address=ip_address,
            )
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ya existe un transportista con el código '{code}' en este espacio.",
            )
        self.db.refresh(row)
        return TenantCarrierRead.model_validate(row)

    def update_carrier(
        self,
        ctx: AuthContext,
        carrier_id: str,
        payload: TenantCarrierUpdate,
        ip_address: Optional[str] = None,
    ) -> TenantCarrierRead:
        row = self.carriers.get_by_id(ctx.tenant.id, carrier_id)
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Transportista no encontrado en este espacio.",
            )

        fields_set = payload.model_fields_set
        if "code" in fields_set and payload.code is not None and payload.code != row.code:
            existing = self.carriers.get_by_code(ctx.tenant.id, payload.code)
            if existing is not None and existing.id != row.id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Ya existe un transportista con el código '{payload.code}' en este espacio.",
                )
            row.code = payload.code

        if "name" in fields_set and payload.name is not None:
            row.name = payload.name
        if "tracking_url_template" in fields_set:
            row.tracking_url_template = payload.tracking_url_template
        if "is_active" in fields_set and payload.is_active is not None:
            row.is_active = payload.is_active

        try:
            self.audit.log(
                action="CARRIER_UPDATED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="tenant_carrier",
                entity_id=row.id,
                details={
                    "name": row.name,
                    "code": row.code,
                    "has_tracking_template": row.tracking_url_template is not None,
                    "is_active": row.is_active,
                },
                ip_address=ip_address,
            )
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="El código de transportista ya está en uso en este espacio.",
            )
        self.db.refresh(row)
        return TenantCarrierRead.model_validate(row)

    def delete_carrier(
        self,
        ctx: AuthContext,
        carrier_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        row = self.carriers.get_by_id(ctx.tenant.id, carrier_id)
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Transportista no encontrado en este espacio.",
            )
        name = row.name
        code = row.code
        self.db.delete(row)
        self.audit.log(
            action="CARRIER_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="tenant_carrier",
            entity_id=carrier_id,
            details={"name": name, "code": code},
            ip_address=ip_address,
        )
        self.db.commit()

    def seed_default_carriers(
        self,
        ctx: AuthContext,
        ip_address: Optional[str] = None,
    ) -> TenantCarrierListResponse:
        """Inserta los transportistas habituales que aún no existan por código en la tienda."""
        existing_codes = {
            r.code for r in self.carriers.list_for_tenant(ctx.tenant.id, only_active=False)
        }
        created_codes: list[str] = []
        for preset in DEFAULT_CARRIER_PRESETS:
            code = str(preset["code"])
            if code in existing_codes:
                continue
            self.carriers.create(
                tenant_id=ctx.tenant.id,
                name=str(preset["name"]),
                code=code,
                tracking_url_template=(
                    str(preset["tracking_url_template"])
                    if preset.get("tracking_url_template")
                    else None
                ),
                is_active=True,
            )
            created_codes.append(code)
        if created_codes:
            self.audit.log(
                action="CARRIER_DEFAULTS_SEEDED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="tenant_carrier",
                entity_id=ctx.tenant.id,
                details={"created_count": len(created_codes)},
                ip_address=ip_address,
            )
            self.db.commit()
        return self.list_carriers(ctx=ctx, only_active=False)
