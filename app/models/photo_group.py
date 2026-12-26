from datetime import datetime
from decimal import Decimal
from typing import Optional
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, SoftDeleteMixin, TimestampMixin


class PhotoGroup(Base, TimestampMixin, SoftDeleteMixin):
    """Grupo/colección de fotos de una prenda (con título, descripción y precio únicos para resubidas en Vinted)."""

    __tablename__ = "photo_groups"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    # Defensa en profundidad: guardamos tenant_id también en photo_groups para aislamiento directo
    tenant_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    garment_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("garments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    group_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    label: Mapped[Optional[str]] = mapped_column(
        String(100),
        nullable=True,
    )

    # Datos específicos de esta variante para copiar y pegar en Vinted
    title: Mapped[str] = mapped_column(
        String(180),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    price: Mapped[Decimal] = mapped_column(
        Numeric(10, 2),
        nullable=False,
    )

    # Check de 'ya cogido / usado' con auditoría de quién y cuándo
    is_taken: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        index=True,
        nullable=False,
    )
    taken_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    taken_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    taken_note: Mapped[Optional[str]] = mapped_column(
        String(200),
        nullable=True,
        default=None,
    )
    times_taken: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
    )

    # Check de 'ya publicado en plataforma de venta' (Vinted, Wallapop, etc.)
    is_published: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        index=True,
        nullable=False,
    )
    published_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )

    created_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    garment = relationship("Garment", back_populates="photo_groups")
    taken_by_user = relationship("User", foreign_keys=[taken_by_user_id])
    photos = relationship(
        "Photo",
        back_populates="group",
        cascade="all, delete-orphan",
    )
