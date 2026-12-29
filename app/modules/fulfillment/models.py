from datetime import datetime
from typing import Optional
import uuid

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class Shipment(Base, TimestampMixin):
    """
    Cola operativa 1:1 con `sales` para el encargado de empaquetado y envíos.
    `status`: 'pending_pack' | 'packed' | 'shipped' | 'issue' | 'cancelled'.
    """

    __tablename__ = "shipments"
    __table_args__ = (
        Index(
            "ix_shipments_tenant_status_created_at",
            "tenant_id",
            "status",
            text("created_at ASC"),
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
        unique=True,
        index=True,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="pending_pack",
        index=True,
    )
    carrier_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("tenant_carriers.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    tracking_number: Mapped[Optional[str]] = mapped_column(
        String(120),
        nullable=True,
        default=None,
    )
    packer_notes: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )
    assigned_packer_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    packed_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    packed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    shipped_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    shipped_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    label_printed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )

    tenant = relationship("Tenant")
    sale = relationship("Sale", back_populates="shipment")
    carrier = relationship("TenantCarrier")
    assigned_packer = relationship("User", foreign_keys=[assigned_packer_user_id])
    packed_by = relationship("User", foreign_keys=[packed_by_user_id])
    shipped_by = relationship("User", foreign_keys=[shipped_by_user_id])
