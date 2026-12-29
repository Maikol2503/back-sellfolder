"""create_shipments_table

Revision ID: b4d9f1a63e28
Revises: a2c7e5b91f04
Create Date: 2026-12-29 21:00:00.000000

"""
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa


revision: str = "b4d9f1a63e28"
down_revision: Union[str, Sequence[str], None] = "a2c7e5b91f04"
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

    if "shipments" not in tables:
        op.create_table(
            "shipments",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("sale_id", sa.String(length=36), nullable=False),
            sa.Column(
                "status",
                sa.String(length=30),
                nullable=False,
                server_default="pending_pack",
            ),
            sa.Column("carrier_id", sa.String(length=36), nullable=True),
            sa.Column("tracking_number", sa.String(length=120), nullable=True),
            sa.Column("packer_notes", sa.Text(), nullable=True),
            sa.Column("assigned_packer_user_id", sa.String(length=36), nullable=True),
            sa.Column("packed_by_user_id", sa.String(length=36), nullable=True),
            sa.Column("packed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("shipped_by_user_id", sa.String(length=36), nullable=True),
            sa.Column("shipped_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("label_printed_at", sa.DateTime(timezone=True), nullable=True),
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
            sa.ForeignKeyConstraint(["carrier_id"], ["tenant_carriers.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(
                ["assigned_packer_user_id"], ["users.id"], ondelete="SET NULL"
            ),
            sa.ForeignKeyConstraint(["packed_by_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["shipped_by_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("sale_id", name="uq_shipments_sale_id"),
        )
        op.create_index("ix_shipments_tenant_id", "shipments", ["tenant_id"], unique=False)
        op.create_index("ix_shipments_sale_id", "shipments", ["sale_id"], unique=True)
        op.create_index("ix_shipments_status", "shipments", ["status"], unique=False)
        op.create_index("ix_shipments_carrier_id", "shipments", ["carrier_id"], unique=False)
        op.create_index(
            "ix_shipments_assigned_packer_user_id",
            "shipments",
            ["assigned_packer_user_id"],
            unique=False,
        )
        op.create_index(
            "ix_shipments_tenant_status_created_at",
            "shipments",
            ["tenant_id", "status", sa.text("created_at ASC")],
            unique=False,
        )

    # Backfill 1:1 para ventas previas que aún no tengan fila en shipments
    inspector = sa.inspect(bind)
    if "sales" in set(inspector.get_table_names()):
        rows = bind.execute(
            sa.text(
                """
                SELECT s.id, s.tenant_id, s.status, s.deleted_at
                FROM sales s
                LEFT JOIN shipments sh ON sh.sale_id = s.id
                WHERE sh.id IS NULL
                """
            )
        ).fetchall()
        for sale_id, tenant_id, sale_status, deleted_at in rows:
            sh_status = (
                "cancelled"
                if (sale_status == "cancelled" or deleted_at is not None)
                else "pending_pack"
            )
            bind.execute(
                sa.text(
                    """
                    INSERT INTO shipments (id, tenant_id, sale_id, status)
                    VALUES (:id, :tenant_id, :sale_id, :status)
                    """
                ),
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": tenant_id,
                    "sale_id": sale_id,
                    "status": sh_status,
                },
            )

    # Enlazar FK notifications.shipment_id -> shipments.id (ON DELETE SET NULL)
    if "notifications" in set(inspector.get_table_names()):
        notif_cols = {c["name"] for c in inspector.get_columns("notifications")}
        if "shipment_id" in notif_cols and not _has_fk_on_column(
            inspector, "notifications", "shipment_id", "shipments"
        ):
            if dialect == "sqlite":
                with op.batch_alter_table("notifications") as batch_op:
                    batch_op.create_foreign_key(
                        "fk_notifications_shipment_id",
                        "shipments",
                        ["shipment_id"],
                        ["id"],
                        ondelete="SET NULL",
                    )
            else:
                op.create_foreign_key(
                    "fk_notifications_shipment_id",
                    "notifications",
                    "shipments",
                    ["shipment_id"],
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
            if (
                fk.get("constrained_columns") == ["shipment_id"]
                and fk.get("referred_table") == "shipments"
            ):
                fk_name = fk.get("name") or "fk_notifications_shipment_id"
                if dialect == "sqlite":
                    with op.batch_alter_table("notifications") as batch_op:
                        batch_op.drop_constraint(fk_name, type_="foreignkey")
                else:
                    op.drop_constraint(fk_name, "notifications", type_="foreignkey")
                break

    if "shipments" in tables:
        op.drop_table("shipments")
