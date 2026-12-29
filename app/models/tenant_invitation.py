from datetime import datetime, timezone
from typing import Optional
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class TenantInvitation(Base):
    """Enlace de invitación seguro (se guarda solo el hash SHA-256 del token)."""

    __tablename__ = "tenant_invitations"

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
    created_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    token_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )

    # Etiqueta opcional para identificar a quién se mandó por WhatsApp (ej. 'Mamá', 'Novia')
    label: Mapped[Optional[str]] = mapped_column(
        String(120),
        nullable=True,
    )
    # Si se define, solo ese correo exacto podrá usar el enlace
    invited_email: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
    )

    # Permisos tipo check que recibirá quien acepte la invitación
    can_view: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_take: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_delete: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_create: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_edit: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_manage_team: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    max_uses: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=None)
    uses_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    accepted_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    accepted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )

    tenant = relationship("Tenant")
    invitation_permissions = relationship(
        "TenantInvitationPermission",
        back_populates="invitation",
        cascade="all, delete-orphan",
    )
