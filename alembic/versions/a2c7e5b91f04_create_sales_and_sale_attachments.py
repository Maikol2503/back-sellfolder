"""create_sales_and_sale_attachments

Revision ID: a2c7e5b91f04
Revises: f1b8c4e29a73
Create Date: 2026-12-29 20:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a2c7e5b91f04"
down_revision: Union[str, Sequence[str], None] = "f1b8c4e29a73"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_fk_on_column(inspector: sa.Inspector, table: str, col: str, ref_table: str) -> bool:
    for fk in inspector.get_foreign_keys(table):
        if fk.get("constrained_columns") == [col] and fk.get("referred_table") == ref_table:
            return True
    return False


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name
    tables = set(inspector.get_table_names())

    if "sales" not in tables:
        op.create_table(
            "sales",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("sale_code", sa.String(length=80), nullable=False),
            sa.Column(
                "is_external_product",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column("product_id", sa.String(length=36), nullable=True),
            sa.Column("folder_id", sa.String(length=36), nullable=True),
            sa.Column("product_code_snapshot", sa.String(length=64), nullable=True),
            sa.Column("product_title_snapshot", sa.String(length=200), nullable=True),
            sa.Column("marketplace_id", sa.String(length=36), nullable=True),
            sa.Column("marketplace_name_snapshot", sa.String(length=80), nullable=False),
            sa.Column("seller_user_id", sa.String(length=36), nullable=True),
            sa.Column("seller_name_snapshot", sa.String(length=120), nullable=False),
            sa.Column("sale_price", sa.Numeric(precision=10, scale=2), nullable=False),
            sa.Column(
                "currency",
                sa.String(length=3),
                nullable=False,
                server_default="EUR",
            ),
            sa.Column("sold_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("shipping_label_url", sa.Text(), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column(
                "status",
                sa.String(length=24),
                nullable=False,
                server_default="confirmed",
            ),
            sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["folder_id"], ["folders.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(
                ["marketplace_id"], ["tenant_marketplaces.id"], ondelete="SET NULL"
            ),
            sa.ForeignKeyConstraint(["seller_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "tenant_id",
                "marketplace_id",
                "sale_code",
                name="uq_sales_tenant_marketplace_code",
            ),
        )
        op.create_index("ix_sales_tenant_id", "sales", ["tenant_id"], unique=False)
        op.create_index("ix_sales_product_id", "sales", ["product_id"], unique=False)
        op.create_index("ix_sales_folder_id", "sales", ["folder_id"], unique=False)
        op.create_index("ix_sales_marketplace_id", "sales", ["marketplace_id"], unique=False)
        op.create_index("ix_sales_seller_user_id", "sales", ["seller_user_id"], unique=False)
        op.create_index("ix_sales_status", "sales", ["status"], unique=False)
        op.create_index("ix_sales_deleted_at", "sales", ["deleted_at"], unique=False)
        op.create_index(
            "ix_sales_tenant_deleted_sold_at",
            "sales",
            ["tenant_id", "deleted_at", sa.text("sold_at DESC")],
            unique=False,
        )
        op.create_index(
            "ix_sales_tenant_seller_sold_at",
            "sales",
            ["tenant_id", "seller_user_id", sa.text("sold_at DESC")],
            unique=False,
        )
        op.create_index(
            "ix_sales_tenant_product_status_deleted",
            "sales",
            ["tenant_id", "product_id", "status", "deleted_at"],
            unique=False,
        )

    if "sale_attachments" not in tables:
        op.create_table(
            "sale_attachments",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("sale_id", sa.String(length=36), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("storage_key", sa.String(length=255), nullable=False),
            sa.Column("original_filename", sa.String(length=255), nullable=False),
            sa.Column("mime_type", sa.String(length=100), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False),
            sa.Column("uploaded_by_user_id", sa.String(length=36), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["uploaded_by_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("storage_key", name="uq_sale_attachments_storage_key"),
        )
        op.create_index(
            "ix_sale_attachments_tenant_id", "sale_attachments", ["tenant_id"], unique=False
        )
        op.create_index(
            "ix_sale_attachments_sale_id", "sale_attachments", ["sale_id"], unique=False
        )
        op.create_index(
            "ix_sale_attachments_tenant_sale_kind",
            "sale_attachments",
            ["tenant_id", "sale_id", "kind"],
            unique=False,
        )

    # Enlazar FK notifications.sale_id -> sales.id (ON DELETE SET NULL)
    inspector = sa.inspect(bind)
    if "notifications" in set(inspector.get_table_names()):
        notif_cols = {c["name"] for c in inspector.get_columns("notifications")}
        if "sale_id" in notif_cols and not _has_fk_on_column(
            inspector, "notifications", "sale_id", "sales"
        ):
            if dialect == "sqlite":
                with op.batch_alter_table("notifications") as batch_op:
                    batch_op.create_foreign_key(
                        "fk_notifications_sale_id",
                        "sales",
                        ["sale_id"],
                        ["id"],
                        ondelete="SET NULL",
                    )
            else:
                op.create_foreign_key(
                    "fk_notifications_sale_id",
                    "notifications",
                    "sales",
                    ["sale_id"],
                    ["id"],
                    ondelete="SET NULL",
                )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name
    tables = set(inspector.get_table_names())

    if "notifications" in tables:
        for fk in inspector.get_foreign_keys("notifications"):
            if fk.get("constrained_columns") == ["sale_id"] and fk.get("referred_table") == "sales":
                fk_name = fk.get("name") or "fk_notifications_sale_id"
                if dialect == "sqlite":
                    with op.batch_alter_table("notifications") as batch_op:
                        batch_op.drop_constraint(fk_name, type_="foreignkey")
                else:
                    op.drop_constraint(fk_name, "notifications", type_="foreignkey")
                break

    if "sale_attachments" in tables:
        op.drop_table("sale_attachments")

    if "sales" in tables:
        op.drop_table("sales")
