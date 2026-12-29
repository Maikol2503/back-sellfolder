from typing import Optional
import uuid

from sqlalchemy import Boolean, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class AiPromptTemplate(Base, TimestampMixin):
    """Plantilla de prompt de IA (Gemini) configurable por tienda y canal (sin JSON)."""

    __tablename__ = "ai_prompt_templates"
    __table_args__ = (
        Index(
            "ix_ai_prompt_templates_tenant_active_default",
            "tenant_id",
            "is_active",
            "is_default",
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
    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    # Ej.: 'vinted' | 'wallapop' | 'ebay' | 'vestiaire' | 'general'
    channel_type: Mapped[str] = mapped_column(
        String(40),
        default="vinted",
        nullable=False,
    )
    prompt_text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
    )
    updated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )

    tenant = relationship("Tenant")
