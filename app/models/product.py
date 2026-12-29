from decimal import Decimal
from typing import Optional
import uuid

from sqlalchemy import ForeignKey, Index, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, SoftDeleteMixin, TimestampMixin


class Product(Base, TimestampMixin, SoftDeleteMixin):
    """Producto (ej. 'Chaqueta azul talla M', código '1234') aislado por espacio de trabajo."""

    __tablename__ = "products"
    # UNIQUE(tenant_id, code) reserva el SKU también mientras el producto está en papelera
    # (deleted_at IS NOT NULL) para garantizar restauraciones sin colisiones; el SKU se libera
    # al eliminar definitivamente el producto o vaciar la papelera. Múltiples code=NULL son válidos.
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_products_tenant_code"),
        Index(
            "ix_products_tenant_deleted_status_created",
            "tenant_id",
            "deleted_at",
            "status",
            text("created_at DESC"),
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
    code: Mapped[Optional[str]] = mapped_column(
        String(50),
        index=True,
        nullable=True,
    )
    name: Mapped[Optional[str]] = mapped_column(
        String(160),
        nullable=True,
        default=None,
    )
    description: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )
    size: Mapped[Optional[str]] = mapped_column(
        String(40),
        nullable=True,
    )
    brand: Mapped[Optional[str]] = mapped_column(
        String(80),
        nullable=True,
    )
    base_price: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(10, 2),
        nullable=True,
    )
    notes: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )
    # Estado general: 'available' | 'sold' | 'archived'
    status: Mapped[str] = mapped_column(
        String(20),
        default="available",
        index=True,
        nullable=False,
    )
    created_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    folders = relationship(
        "Folder",
        back_populates="product",
        cascade="all, delete-orphan",
    )
    all_photos = relationship(
        "Photo",
        cascade="all, delete-orphan",
        overlaps="photos,folder",
    )
    attribute_values = relationship(
        "ProductAttributeValue",
        back_populates="product",
        cascade="all, delete-orphan",
    )
