from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
import uuid

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class Sale(Base, TimestampMixin):
    """
    Registro de ventas reales (internas del catálogo o externas fuera de plataforma).
    Conserva snapshots de producto, marketplace y vendedor para preservar el historial
    aunque se eliminen entidades referenciadas (ON DELETE SET NULL).
    """

    __tablename__ = "sales"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "marketplace_id",
            "sale_code",
            name="uq_sales_tenant_marketplace_code",
        ),
        Index(
            "ix_sales_tenant_deleted_sold_at",
            "tenant_id",
            "deleted_at",
            text("sold_at DESC"),
        ),
        Index(
            "ix_sales_tenant_seller_sold_at",
            "tenant_id",
            "seller_user_id",
            text("sold_at DESC"),
        ),
        Index(
            "ix_sales_tenant_product_status_deleted",
            "tenant_id",
            "product_id",
            "status",
            "deleted_at",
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
    sale_code: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )
    is_external_product: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    product_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("products.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    folder_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("folders.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    product_code_snapshot: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        default=None,
    )
    product_title_snapshot: Mapped[Optional[str]] = mapped_column(
        String(200),
        nullable=True,
        default=None,
    )
    marketplace_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("tenant_marketplaces.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    marketplace_name_snapshot: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )
    seller_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    seller_name_snapshot: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )
    sale_price: Mapped[Decimal] = mapped_column(
        Numeric(10, 2),
        nullable=False,
    )
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="EUR",
    )
    sold_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    shipping_label_url: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )
    notes: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )
    # 'confirmed' | 'cancelled'
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="confirmed",
        index=True,
    )
    is_exported_excel: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("0"),
    )
    created_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        index=True,
    )

    tenant = relationship("Tenant")
    product = relationship("Product")
    folder = relationship("Folder")
    marketplace = relationship("TenantMarketplace")
    seller_user = relationship("User", foreign_keys=[seller_user_id])
    created_by_user = relationship("User", foreign_keys=[created_by_user_id])
    attachments = relationship(
        "SaleAttachment",
        back_populates="sale",
        cascade="all, delete-orphan",
        order_by="SaleAttachment.created_at.asc()",
    )
    items = relationship(
        "SaleItem",
        back_populates="sale",
        cascade="all, delete-orphan",
        order_by="SaleItem.position.asc(), SaleItem.created_at.asc()",
    )
    shipment = relationship(
        "Shipment",
        back_populates="sale",
        uselist=False,
        cascade="all, delete-orphan",
    )


class SaleItem(Base, TimestampMixin):
    """
    Línea individual de producto dentro de una venta (soporta ventas de lote con N prendas,
    1 sola etiqueta y precio dividido o individual por prenda).
    """

    __tablename__ = "sale_items"
    __table_args__ = (
        Index(
            "ix_sale_items_tenant_sale_position",
            "tenant_id",
            "sale_id",
            "position",
        ),
        Index(
            "ix_sale_items_tenant_product",
            "tenant_id",
            "product_id",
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
    sale_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("sales.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    product_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("products.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    folder_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("folders.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    product_code_snapshot: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        default=None,
    )
    product_title_snapshot: Mapped[Optional[str]] = mapped_column(
        String(200),
        nullable=True,
        default=None,
    )
    unit_price: Mapped[Decimal] = mapped_column(
        Numeric(10, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    position: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    sale = relationship("Sale", back_populates="items")
    product = relationship("Product")
    folder = relationship("Folder")


class SaleAttachment(Base, TimestampMixin):
    """
    Archivos privados en R2/disco asociados a una venta bajo
    `tenants/{tenant_id}/sales/{sale_id}/{uuid}.{ext}`.
    `kind`: 'shipping_label' | 'item_reference' | 'package_evidence'.
    """

    __tablename__ = "sale_attachments"
    __table_args__ = (
        Index(
            "ix_sale_attachments_tenant_sale_kind",
            "tenant_id",
            "sale_id",
            "kind",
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
    sale_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("sales.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        unique=True,
    )
    original_filename: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    mime_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    size_bytes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    uploaded_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )

    sale = relationship("Sale", back_populates="attachments")
    uploaded_by_user = relationship("User", foreign_keys=[uploaded_by_user_id])
