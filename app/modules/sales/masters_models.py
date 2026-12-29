from decimal import Decimal
from typing import Optional
import uuid

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class TenantMarketplace(Base, TimestampMixin):
    """Catálogo maestro de canales/marketplaces de venta configurables por tienda."""

    __tablename__ = "tenant_marketplaces"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "code",
            name="uq_tenant_marketplaces_tenant_code",
        ),
        Index(
            "ix_tenant_marketplaces_tenant_active_name",
            "tenant_id",
            "is_active",
            "name",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    tenant_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )
    code: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    color_hex: Mapped[Optional[str]] = mapped_column(
        String(7),
        nullable=True,
        default=None,
    )
    default_commission_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    tenant = relationship("Tenant")


class TenantCarrier(Base, TimestampMixin):
    """Catálogo maestro de transportistas/agencias de envío configurables por tienda."""

    __tablename__ = "tenant_carriers"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "code",
            name="uq_tenant_carriers_tenant_code",
        ),
        Index(
            "ix_tenant_carriers_tenant_active_name",
            "tenant_id",
            "is_active",
            "name",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    tenant_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )
    code: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    tracking_url_template: Mapped[Optional[str]] = mapped_column(
        String(500),
        nullable=True,
        default=None,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    tenant = relationship("Tenant")
