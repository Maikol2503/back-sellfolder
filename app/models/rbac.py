from datetime import datetime, timezone
from typing import Optional
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class Permission(Base, TimestampMixin):
    """Catálogo maestro global de permisos granulares por módulo (RBAC 100% relacional)."""

    __tablename__ = "permissions"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    code: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )
    module: Mapped[str] = mapped_column(
        String(32),
        index=True,
        nullable=False,
    )
    description: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
    )


class TenantRole(Base, TimestampMixin):
    """Plantilla de rol aislada por tienda (ej. Vendedor, Creador, Empaquetador)."""

    __tablename__ = "tenant_roles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_tenant_roles_tenant_code"),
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
    code: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )
    description: Mapped[Optional[str]] = mapped_column(
        String(200),
        nullable=True,
        default=None,
    )
    is_system: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )

    tenant = relationship("Tenant")
    role_permissions = relationship(
        "TenantRolePermission",
        back_populates="role",
        cascade="all, delete-orphan",
    )


class TenantRolePermission(Base):
    """Tabla puente N:M entre plantillas de rol de tienda y permisos globales."""

    __tablename__ = "tenant_role_permissions"
    __table_args__ = (
        UniqueConstraint(
            "role_id",
            "permission_id",
            name="uq_tenant_role_permissions_role_perm",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    role_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tenant_roles.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    permission_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("permissions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    role = relationship("TenantRole", back_populates="role_permissions")
    permission = relationship("Permission")


class TenantMemberPermission(Base):
    """Tabla puente N:M con las capacidades activas de un miembro en una tienda."""

    __tablename__ = "tenant_member_permissions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_member_id",
            "permission_id",
            name="uq_tenant_member_permissions_member_perm",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    tenant_member_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tenant_members.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    permission_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("permissions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )

    member = relationship("TenantMember", back_populates="member_permissions")
    permission = relationship("Permission")


class TenantInvitationPermission(Base):
    """Tabla puente N:M con los permisos asignados a una invitación pendiente."""

    __tablename__ = "tenant_invitation_permissions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_invitation_id",
            "permission_id",
            name="uq_tenant_invitation_permissions_inv_perm",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    tenant_invitation_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tenant_invitations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    permission_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("permissions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )

    invitation = relationship("TenantInvitation", back_populates="invitation_permissions")
    permission = relationship("Permission")
