from decimal import Decimal
from typing import Optional
import uuid

from sqlalchemy import ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, SoftDeleteMixin, TimestampMixin


class Garment(Base, TimestampMixin, SoftDeleteMixin):
    """Prenda de ropa (ej. 'Camiseta azul talla M', código '1234') aislada por tienda."""

    __tablename__ = "garments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_garments_tenant_code"),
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

    photo_groups = relationship(
        "PhotoGroup",
        back_populates="garment",
        cascade="all, delete-orphan",
    )
    all_photos = relationship(
        "Photo",
        cascade="all, delete-orphan",
        overlaps="photos,group",
    )
