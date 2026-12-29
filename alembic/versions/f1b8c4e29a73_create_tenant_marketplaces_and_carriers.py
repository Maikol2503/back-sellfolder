"""create_tenant_marketplaces_and_carriers

Revision ID: f1b8c4e29a73
Revises: e7a3c5d91b24
Create Date: 2026-12-29 20:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1b8c4e29a73"
down_revision: Union[str, Sequence[str], None] = "e7a3c5d91b24"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "tenant_marketplaces" not in tables:
        op.create_table(
            "tenant_marketplaces",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("name", sa.String(length=80), nullable=False),
            sa.Column("code", sa.String(length=64), nullable=False),
            sa.Column("color_hex", sa.String(length=7), nullable=True),
            sa.Column(
                "default_commission_pct",
                sa.Numeric(precision=5, scale=2),
                nullable=False,
                server_default=sa.text("0.00"),
            ),
            sa.Column(
                "is_active",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            ),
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
            sa.ForeignKeyConstraint(
                ["tenant_id"],
                ["tenants.id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "tenant_id",
                "code",
                name="uq_tenant_marketplaces_tenant_code",
            ),
        )
        op.create_index(
            "ix_tenant_marketplaces_tenant_id",
            "tenant_marketplaces",
            ["tenant_id"],
            unique=False,
        )
        op.create_index(
            "ix_tenant_marketplaces_tenant_active_name",
            "tenant_marketplaces",
            ["tenant_id", "is_active", "name"],
            unique=False,
        )

    if "tenant_carriers" not in tables:
        op.create_table(
            "tenant_carriers",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("name", sa.String(length=80), nullable=False),
            sa.Column("code", sa.String(length=64), nullable=False),
            sa.Column("tracking_url_template", sa.String(length=500), nullable=True),
            sa.Column(
                "is_active",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            ),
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
            sa.ForeignKeyConstraint(
                ["tenant_id"],
                ["tenants.id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "tenant_id",
                "code",
                name="uq_tenant_carriers_tenant_code",
            ),
        )
        op.create_index(
            "ix_tenant_carriers_tenant_id",
            "tenant_carriers",
            ["tenant_id"],
            unique=False,
        )
        op.create_index(
            "ix_tenant_carriers_tenant_active_name",
            "tenant_carriers",
            ["tenant_id", "is_active", "name"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "tenant_carriers" in tables:
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("tenant_carriers")}
        for idx_name in (
            "ix_tenant_carriers_tenant_active_name",
            "ix_tenant_carriers_tenant_id",
        ):
            if idx_name in existing_indexes:
                op.drop_index(idx_name, table_name="tenant_carriers")
        op.drop_table("tenant_carriers")

    if "tenant_marketplaces" in tables:
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("tenant_marketplaces")}
        for idx_name in (
            "ix_tenant_marketplaces_tenant_active_name",
            "ix_tenant_marketplaces_tenant_id",
        ):
            if idx_name in existing_indexes:
                op.drop_index(idx_name, table_name="tenant_marketplaces")
        op.drop_table("tenant_marketplaces")
