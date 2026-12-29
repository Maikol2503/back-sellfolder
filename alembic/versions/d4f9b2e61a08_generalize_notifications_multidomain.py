"""generalize_notifications_multidomain

Revision ID: d4f9b2e61a08
Revises: c8e1a5d34f79
Create Date: 2026-12-29 19:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4f9b2e61a08"
down_revision: Union[str, Sequence[str], None] = "c8e1a5d34f79"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name
    tables = set(inspector.get_table_names())

    if "notifications" not in tables:
        return

    existing_cols = {c["name"] for c in inspector.get_columns("notifications")}
    existing_indexes = {idx.get("name") for idx in inspector.get_indexes("notifications")}

    columns_to_add = [
        (
            "entity_type",
            sa.Column(
                "entity_type",
                sa.String(length=20),
                nullable=False,
                server_default="product",
            ),
        ),
        ("sale_id", sa.Column("sale_id", sa.String(length=36), nullable=True)),
        ("shipment_id", sa.Column("shipment_id", sa.String(length=36), nullable=True)),
        ("reference_code", sa.Column("reference_code", sa.String(length=80), nullable=True)),
        ("reference_title", sa.Column("reference_title", sa.String(length=200), nullable=True)),
        (
            "reference_subtitle",
            sa.Column("reference_subtitle", sa.String(length=200), nullable=True),
        ),
    ]

    for col_name, col_obj in columns_to_add:
        if col_name not in existing_cols:
            op.add_column("notifications", col_obj)

    for idx_name, col_name in (
        (op.f("ix_notifications_entity_type"), "entity_type"),
        (op.f("ix_notifications_sale_id"), "sale_id"),
        (op.f("ix_notifications_shipment_id"), "shipment_id"),
    ):
        if idx_name not in existing_indexes:
            op.create_index(idx_name, "notifications", [col_name], unique=False)

    # Backfill idempotente de snapshots escalares desde columnas de producto existentes
    subtitle_expr = (
        "('Carpeta ' || folder_number)"
        if dialect == "sqlite"
        else "CONCAT('Carpeta ', folder_number)"
    )
    bind.execute(
        sa.text(
            f"UPDATE notifications "
            f"SET "
            f"  entity_type = COALESCE(NULLIF(entity_type, ''), 'product'), "
            f"  reference_code = COALESCE(reference_code, product_code), "
            f"  reference_title = COALESCE(reference_title, product_name), "
            f"  reference_subtitle = CASE "
            f"    WHEN reference_subtitle IS NOT NULL THEN reference_subtitle "
            f"    WHEN folder_number IS NOT NULL THEN {subtitle_expr} "
            f"    ELSE NULL "
            f"  END"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name
    tables = set(inspector.get_table_names())

    if "notifications" not in tables:
        return

    existing_cols = {c["name"] for c in inspector.get_columns("notifications")}
    existing_indexes = {idx.get("name") for idx in inspector.get_indexes("notifications")}

    for idx_name in (
        op.f("ix_notifications_shipment_id"),
        op.f("ix_notifications_sale_id"),
        op.f("ix_notifications_entity_type"),
    ):
        if idx_name in existing_indexes:
            op.drop_index(idx_name, table_name="notifications")

    drop_cols = [
        c
        for c in (
            "reference_subtitle",
            "reference_title",
            "reference_code",
            "shipment_id",
            "sale_id",
            "entity_type",
        )
        if c in existing_cols
    ]

    if drop_cols:
        if dialect == "sqlite":
            with op.batch_alter_table("notifications") as batch_op:
                for col_name in drop_cols:
                    batch_op.drop_column(col_name)
        else:
            for col_name in drop_cols:
                op.drop_column("notifications", col_name)
