from datetime import date
from decimal import Decimal
from typing import Optional
import uuid

from sqlalchemy import (
    Boolean,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class AttributeDefinition(Base, TimestampMixin):
    """Definición de atributo dinámico por tienda (100% relacional, sin columnas JSON)."""

    __tablename__ = "attribute_definitions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "entity_type",
            "code",
            name="uq_attribute_definitions_tenant_entity_code",
        ),
        Index(
            "ix_attribute_definitions_tenant_entity_pos",
            "tenant_id",
            "entity_type",
            "position",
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
    # 'product' | 'folder' | 'sale'
    entity_type: Mapped[str] = mapped_column(
        String(20),
        default="product",
        nullable=False,
    )
    code: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    label: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    # 'text' | 'number' | 'boolean' | 'date' | 'select'
    data_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )
    unit: Mapped[Optional[str]] = mapped_column(
        String(24),
        nullable=True,
        default=None,
    )
    is_required: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )
    is_filterable: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
    )
    position: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
    )

    options = relationship(
        "AttributeOption",
        back_populates="attribute",
        cascade="all, delete-orphan",
        order_by="AttributeOption.position.asc(), AttributeOption.label.asc()",
    )
    product_values = relationship(
        "ProductAttributeValue",
        back_populates="attribute",
        cascade="all, delete-orphan",
    )


class AttributeOption(Base, TimestampMixin):
    """Opción predefinida para atributos dinámicos de tipo 'select'."""

    __tablename__ = "attribute_options"
    __table_args__ = (
        UniqueConstraint(
            "attribute_id",
            "value",
            name="uq_attribute_options_attr_value",
        ),
        Index(
            "ix_attribute_options_tenant_attr_pos",
            "tenant_id",
            "attribute_id",
            "position",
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
    attribute_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("attribute_definitions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    value: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    label: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
    )

    attribute = relationship("AttributeDefinition", back_populates="options")


class ProductAttributeValue(Base, TimestampMixin):
    """Valor tipado de un atributo dinámico asignado a un producto (modelo híbrido 3FN)."""

    __tablename__ = "product_attribute_values"
    __table_args__ = (
        UniqueConstraint(
            "product_id",
            "attribute_id",
            name="uq_product_attribute_values_product_attr",
        ),
        Index(
            "ix_pav_tenant_attr_option",
            "tenant_id",
            "attribute_id",
            "option_id",
        ),
        Index(
            "ix_pav_tenant_attr_number",
            "tenant_id",
            "attribute_id",
            "value_number",
        ),
        Index(
            "ix_pav_tenant_attr_bool",
            "tenant_id",
            "attribute_id",
            "value_bool",
        ),
        Index(
            "ix_pav_tenant_attr_date",
            "tenant_id",
            "attribute_id",
            "value_date",
        ),
        Index(
            "ix_pav_tenant_attr_text",
            "tenant_id",
            "attribute_id",
            "value_text",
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
    attribute_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("attribute_definitions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    option_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("attribute_options.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        default=None,
    )
    value_text: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )
    value_number: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(14, 4),
        nullable=True,
        default=None,
    )
    value_bool: Mapped[Optional[bool]] = mapped_column(
        Boolean,
        nullable=True,
        default=None,
    )
    value_date: Mapped[Optional[date]] = mapped_column(
        Date,
        nullable=True,
        default=None,
    )

    product = relationship("Product", back_populates="attribute_values")
    attribute = relationship("AttributeDefinition", back_populates="product_values")
    option = relationship("AttributeOption")
