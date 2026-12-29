from datetime import datetime, timezone
from typing import Optional
import uuid

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class AuditLog(Base):
    """Registro inmutable de eventos críticos de seguridad y acciones del equipo (sin JSON)."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index(
            "ix_audit_logs_tenant_created",
            "tenant_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_audit_logs_tenant_action_created",
            "tenant_id",
            "action",
            text("created_at DESC"),
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    tenant_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    action: Mapped[str] = mapped_column(
        String(64),
        index=True,
        nullable=False,
    )
    entity_type: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
    )
    entity_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        nullable=True,
    )
    ip_address: Mapped[Optional[str]] = mapped_column(
        String(45),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )

    user = relationship("User")
    changes = relationship(
        "AuditLogChange",
        back_populates="audit_log",
        cascade="all, delete-orphan",
    )


class AuditLogChange(Base):
    """Cambio o atributo normalizado asociado a un registro de auditoría (100% relacional, sin JSON)."""

    __tablename__ = "audit_log_changes"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    audit_log_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("audit_logs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    field_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    old_value: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )
    new_value: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )

    audit_log = relationship("AuditLog", back_populates="changes")
