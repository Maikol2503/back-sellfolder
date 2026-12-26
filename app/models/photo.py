from typing import Optional
import uuid

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, SoftDeleteMixin, TimestampMixin


class Photo(Base, TimestampMixin, SoftDeleteMixin):
    """Foto individual perteneciente a un PhotoGroup, almacenada sin EXIF y con nombre UUID."""

    __tablename__ = "photos"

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
    garment_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("garments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    group_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("photo_groups.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    # Ruta relativa controlada por el servidor: <tenant_id>/<group_id>/<uuid>.<ext>
    storage_key: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
    )
    original_filename: Mapped[str] = mapped_column(
        String(180),
        nullable=False,
    )
    mime_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )
    file_size_bytes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    width: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    height: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    position: Mapped[int] = mapped_column(
        Integer,
        default=1,
        nullable=False,
    )
    sha256_hash: Mapped[str] = mapped_column(
        String(64),
        index=True,
        nullable=False,
    )
    uploaded_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    group = relationship("PhotoGroup", back_populates="photos")
