from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.sales.masters_models import TenantCarrier, TenantMarketplace


class TenantMarketplaceRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_for_tenant(
        self,
        tenant_id: str,
        only_active: bool = False,
    ) -> list[TenantMarketplace]:
        stmt = select(TenantMarketplace).where(TenantMarketplace.tenant_id == tenant_id)
        if only_active:
            stmt = stmt.where(TenantMarketplace.is_active.is_(True))
        stmt = stmt.order_by(
            TenantMarketplace.is_active.desc(),
            TenantMarketplace.name.asc(),
        )
        return list(self.db.scalars(stmt).all())

    def get_by_id(
        self,
        tenant_id: str,
        marketplace_id: str,
    ) -> Optional[TenantMarketplace]:
        stmt = select(TenantMarketplace).where(
            TenantMarketplace.id == marketplace_id,
            TenantMarketplace.tenant_id == tenant_id,
        )
        return self.db.scalar(stmt)

    def get_by_code(
        self,
        tenant_id: str,
        code: str,
    ) -> Optional[TenantMarketplace]:
        stmt = select(TenantMarketplace).where(
            TenantMarketplace.tenant_id == tenant_id,
            TenantMarketplace.code == code,
        )
        return self.db.scalar(stmt)

    def create(
        self,
        *,
        tenant_id: str,
        name: str,
        code: str,
        color_hex: Optional[str] = None,
        default_commission_pct: Decimal = Decimal("0.00"),
        is_active: bool = True,
    ) -> TenantMarketplace:
        row = TenantMarketplace(
            tenant_id=tenant_id,
            name=name,
            code=code,
            color_hex=color_hex,
            default_commission_pct=default_commission_pct,
            is_active=is_active,
        )
        self.db.add(row)
        self.db.flush()
        return row


class TenantCarrierRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_for_tenant(
        self,
        tenant_id: str,
        only_active: bool = False,
    ) -> list[TenantCarrier]:
        stmt = select(TenantCarrier).where(TenantCarrier.tenant_id == tenant_id)
        if only_active:
            stmt = stmt.where(TenantCarrier.is_active.is_(True))
        stmt = stmt.order_by(
            TenantCarrier.is_active.desc(),
            TenantCarrier.name.asc(),
        )
        return list(self.db.scalars(stmt).all())

    def get_by_id(
        self,
        tenant_id: str,
        carrier_id: str,
    ) -> Optional[TenantCarrier]:
        stmt = select(TenantCarrier).where(
            TenantCarrier.id == carrier_id,
            TenantCarrier.tenant_id == tenant_id,
        )
        return self.db.scalar(stmt)

    def get_by_code(
        self,
        tenant_id: str,
        code: str,
    ) -> Optional[TenantCarrier]:
        stmt = select(TenantCarrier).where(
            TenantCarrier.tenant_id == tenant_id,
            TenantCarrier.code == code,
        )
        return self.db.scalar(stmt)

    def create(
        self,
        *,
        tenant_id: str,
        name: str,
        code: str,
        tracking_url_template: Optional[str] = None,
        is_active: bool = True,
    ) -> TenantCarrier:
        row = TenantCarrier(
            tenant_id=tenant_id,
            name=name,
            code=code,
            tracking_url_template=tracking_url_template,
            is_active=is_active,
        )
        self.db.add(row)
        self.db.flush()
        return row
