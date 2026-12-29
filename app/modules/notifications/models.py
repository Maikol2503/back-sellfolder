from datetime import datetime
from typing import Optional
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class Notification(Base, TimestampMixin):
    """
    Notificaciones persistentes por miembro y espacio de trabajo.
    Guarda un snapshot de los datos del producto/carpeta para que la notificación
    permanezca intacta incluso si el dueño elimina el producto y sus fotos de R2.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        Index(
            "ix_notifications_tenant_recipient_read_created",
            "tenant_id",
            "recipient_user_id",
            "is_read",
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
    recipient_user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    actor_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    # FKs opcionales tipadas (ON DELETE SET NULL) para conservar el aviso aunque se elimine la entidad.
    # product_id ya apunta a products.id; sale_id y shipment_id quedan listos para enlazar FK en Bloque 6.
    product_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("products.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    sale_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("sales.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    shipment_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("shipments.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )

    # Dominio y snapshots escalares multidominio (100% relacional, sin JSON)
    # entity_type: 'product' | 'sale' | 'shipment'
    entity_type: Mapped[str] = mapped_column(
        String(20),
        default="product",
        server_default="product",
        index=True,
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
    )
    message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    reference_code: Mapped[Optional[str]] = mapped_column(
        String(80),
        nullable=True,
        default=None,
    )
    reference_title: Mapped[Optional[str]] = mapped_column(
        String(200),
        nullable=True,
        default=None,
    )
    reference_subtitle: Mapped[Optional[str]] = mapped_column(
        String(200),
        nullable=True,
        default=None,
    )

    product_code: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        default=None,
    )
    product_name: Mapped[Optional[str]] = mapped_column(
        String(200),
        nullable=True,
        default=None,
    )
    folder_number: Mapped[Optional[int]] = mapped_column(
        Integer,
        nullable=True,
        default=None,
    )
    actor_name: Mapped[Optional[str]] = mapped_column(
        String(120),
        nullable=True,
        default=None,
    )
    cover_photo_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        nullable=True,
        default=None,
    )
    thumbnail_data_url: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )

    is_read: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        index=True,
        nullable=False,
    )
    read_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )

    recipient = relationship("User", foreign_keys=[recipient_user_id])


class PushSubscription(Base, TimestampMixin):
    """Suscripción Web Push (VAPID) por dispositivo y usuario."""

    __tablename__ = "push_subscriptions"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    tenant_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    endpoint: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    p256dh: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    auth: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
