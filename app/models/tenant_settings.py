from typing import Optional
import uuid

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class TenantSettings(Base, TimestampMixin):
    """
    Configuración aislada por tienda (1:1 con tenants).
    Combina columnas tipadas para ajustes críticos (optimización de fotos)
    con un campo JSON extensible (`extra_settings`) para futuras secciones
    (IA, plantillas de Vinted, automatizaciones, etc.).
    """

    __tablename__ = "tenant_settings"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    tenant_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )

    # --- Sección: Optimización inteligente de fotos al subir ---
    image_optimization_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
    )
    image_max_dimension_px: Mapped[int] = mapped_column(
        Integer,
        default=1080,
        nullable=False,
    )
    image_quality: Mapped[int] = mapped_column(
        Integer,
        default=76,
        nullable=False,
    )
    image_output_format: Mapped[str] = mapped_column(
        String(16),
        default="jpeg",
        nullable=False,
    )

    # --- Sección: Prompt personalizado de IA por tienda (NULL = usa DEFAULT_VINTED_AI_PROMPT) ---
    ai_custom_prompt: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )

    # --- Bolsillo JSON extensible para futuras configuraciones sin romper esquema ---
    extra_settings: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )

    updated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )

    tenant = relationship("Tenant")
