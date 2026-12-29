from datetime import datetime
from decimal import Decimal
from typing import Optional
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, SoftDeleteMixin, TimestampMixin


class Folder(Base, TimestampMixin, SoftDeleteMixin):
    """Carpeta de un producto (con archivos/fotos, título, descripción y precio únicos para publicar)."""

    __tablename__ = "folders"
    __table_args__ = (
        UniqueConstraint(
            "product_id",
            "folder_number",
            name="uq_folders_product_folder_number",
        ),
        Index(
            "ix_folders_tenant_product_deleted_number",
            "tenant_id",
            "product_id",
            "deleted_at",
            "folder_number",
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
    product_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("products.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    folder_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    label: Mapped[Optional[str]] = mapped_column(
        String(100),
        nullable=True,
    )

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

    product = relationship("Product", back_populates="folders")
    taken_by_user = relationship("User", foreign_keys=[taken_by_user_id])
    photos = relationship(
        "Photo",
        back_populates="folder",
        cascade="all, delete-orphan",
    )
