"""create_dynamic_attributes_tables

Revision ID: b1d6e3a89c42
Revises: a9e4c7f12b60
Create Date: 2026-12-29 18:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b1d6e3a89c42"
down_revision: Union[str, Sequence[str], None] = "a9e4c7f12b60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # 1. attribute_definitions
    if "attribute_definitions" not in tables:
        op.create_table(
            "attribute_definitions",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("entity_type", sa.String(length=20), nullable=False),
            sa.Column("code", sa.String(length=64), nullable=False),
            sa.Column("label", sa.String(length=100), nullable=False),
            sa.Column("data_type", sa.String(length=20), nullable=False),
            sa.Column("unit", sa.String(length=24), nullable=True),
            sa.Column("is_required", sa.Boolean(), nullable=False),
            sa.Column("is_filterable", sa.Boolean(), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_id"],
                ["tenants.id"],
                name=op.f("fk_attribute_definitions_tenant_id_tenants"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_attribute_definitions")),
            sa.UniqueConstraint(
                "tenant_id",
                "entity_type",
                "code",
                name="uq_attribute_definitions_tenant_entity_code",
            ),
        )
        op.create_index(
            op.f("ix_attribute_definitions_tenant_id"),
            "attribute_definitions",
            ["tenant_id"],
            unique=False,
        )
        op.create_index(
            "ix_attribute_definitions_tenant_entity_pos",
            "attribute_definitions",
            ["tenant_id", "entity_type", "position"],
            unique=False,
        )

    # 2. attribute_options
    if "attribute_options" not in tables:
        op.create_table(
            "attribute_options",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("attribute_id", sa.String(length=36), nullable=False),
            sa.Column("value", sa.String(length=100), nullable=False),
            sa.Column("label", sa.String(length=120), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_id"],
                ["tenants.id"],
                name=op.f("fk_attribute_options_tenant_id_tenants"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["attribute_id"],
                ["attribute_definitions.id"],
                name=op.f("fk_attribute_options_attribute_id_attribute_definitions"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_attribute_options")),
            sa.UniqueConstraint(
                "attribute_id",
                "value",
                name="uq_attribute_options_attr_value",
            ),
        )
        op.create_index(
            op.f("ix_attribute_options_tenant_id"),
            "attribute_options",
            ["tenant_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_attribute_options_attribute_id"),
            "attribute_options",
            ["attribute_id"],
            unique=False,
        )
        op.create_index(
            "ix_attribute_options_tenant_attr_pos",
            "attribute_options",
            ["tenant_id", "attribute_id", "position"],
            unique=False,
        )

    # 3. product_attribute_values
    if "product_attribute_values" not in tables:
        op.create_table(
            "product_attribute_values",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("product_id", sa.String(length=36), nullable=False),
            sa.Column("attribute_id", sa.String(length=36), nullable=False),
            sa.Column("option_id", sa.String(length=36), nullable=True),
            sa.Column("value_text", sa.String(length=255), nullable=True),
            sa.Column("value_number", sa.Numeric(precision=14, scale=4), nullable=True),
            sa.Column("value_bool", sa.Boolean(), nullable=True),
            sa.Column("value_date", sa.Date(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_id"],
                ["tenants.id"],
                name=op.f("fk_product_attribute_values_tenant_id_tenants"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["product_id"],
                ["products.id"],
                name=op.f("fk_product_attribute_values_product_id_products"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["attribute_id"],
                ["attribute_definitions.id"],
                name=op.f("fk_product_attribute_values_attribute_id_attribute_definitions"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["option_id"],
                ["attribute_options.id"],
                name=op.f("fk_product_attribute_values_option_id_attribute_options"),
                ondelete="SET NULL",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_product_attribute_values")),
            sa.UniqueConstraint(
                "product_id",
                "attribute_id",
                name="uq_product_attribute_values_product_attr",
            ),
        )
        op.create_index(
            op.f("ix_product_attribute_values_tenant_id"),
            "product_attribute_values",
            ["tenant_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_product_attribute_values_product_id"),
            "product_attribute_values",
            ["product_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_product_attribute_values_attribute_id"),
            "product_attribute_values",
            ["attribute_id"],
            unique=False,
        )
        op.create_index(
            op.f("ix_product_attribute_values_option_id"),
            "product_attribute_values",
            ["option_id"],
            unique=False,
        )
        op.create_index(
            "ix_pav_tenant_attr_option",
            "product_attribute_values",
            ["tenant_id", "attribute_id", "option_id"],
            unique=False,
        )
        op.create_index(
            "ix_pav_tenant_attr_number",
            "product_attribute_values",
            ["tenant_id", "attribute_id", "value_number"],
            unique=False,
        )
        op.create_index(
            "ix_pav_tenant_attr_bool",
            "product_attribute_values",
            ["tenant_id", "attribute_id", "value_bool"],
            unique=False,
        )
        op.create_index(
            "ix_pav_tenant_attr_date",
            "product_attribute_values",
            ["tenant_id", "attribute_id", "value_date"],
            unique=False,
        )
        op.create_index(
            "ix_pav_tenant_attr_text",
            "product_attribute_values",
            ["tenant_id", "attribute_id", "value_text"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for table_name in (
        "product_attribute_values",
        "attribute_options",
        "attribute_definitions",
    ):
        if table_name in tables:
            op.drop_table(table_name)
