"""add sales.is_exported_excel column

Revision ID: c5e8a2f71d39
Revises: b4d9f1a63e28
Create Date: 2026-12-29 22:57:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c5e8a2f71d39"
down_revision: Union[str, Sequence[str], None] = "b4d9f1a63e28"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "sales" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("sales")}
    if "is_exported_excel" not in cols:
        op.add_column(
            "sales",
            sa.Column(
                "is_exported_excel",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "sales" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("sales")}
    if "is_exported_excel" in cols:
        op.drop_column("sales", "is_exported_excel")
