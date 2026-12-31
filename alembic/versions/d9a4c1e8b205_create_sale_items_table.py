"""create sale_items table for bundle sales

Revision ID: d9a4c1e8b205
Revises: c5e8a2f71d39
Create Date: 2026-12-31 12:38:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9a4c1e8b205"
down_revision: Union[str, Sequence[str], None] = "c5e8a2f71d39"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "sale_items" in inspector.get_table_names():
        return

    table_kwargs = {}
    if bind.dialect.name.startswith("mysql"):
        table_kwargs["mysql_charset"] = "utf8mb4"
        table_kwargs["mysql_collate"] = "utf8mb4_unicode_ci"

    op.create_table(
        "sale_items",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("sale_id", sa.String(length=36), nullable=False),
        sa.Column("product_id", sa.String(length=36), nullable=True),
        sa.Column("folder_id", sa.String(length=36), nullable=True),
        sa.Column("product_code_snapshot", sa.String(length=64), nullable=True),
        sa.Column("product_title_snapshot", sa.String(length=200), nullable=True),
        sa.Column(
            "unit_price",
            sa.Numeric(precision=10, scale=2),
            nullable=False,
            server_default=sa.text("0.00"),
        ),
        sa.Column(
            "position",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_sale_items_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["sale_id"],
            ["sales.id"],
            name="fk_sale_items_sale_id_sales",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_sale_items_product_id_products",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["folder_id"],
            ["folders.id"],
            name="fk_sale_items_folder_id_folders",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        **table_kwargs,
    )
    op.create_index("ix_sale_items_tenant_id", "sale_items", ["tenant_id"], unique=False)
    op.create_index("ix_sale_items_sale_id", "sale_items", ["sale_id"], unique=False)
    op.create_index("ix_sale_items_product_id", "sale_items", ["product_id"], unique=False)
    op.create_index("ix_sale_items_folder_id", "sale_items", ["folder_id"], unique=False)
    op.create_index(
        "ix_sale_items_tenant_sale_position",
        "sale_items",
        ["tenant_id", "sale_id", "position"],
        unique=False,
    )
    op.create_index(
        "ix_sale_items_tenant_product",
        "sale_items",
        ["tenant_id", "product_id"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "sale_items" not in inspector.get_table_names():
        return
    op.drop_table("sale_items")
