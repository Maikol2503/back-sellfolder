"""add_photo_thumb_storage_key

Revision ID: e7a3c5d91b24
Revises: d4f9b2e61a08
Create Date: 2026-12-29 19:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e7a3c5d91b24"
down_revision: Union[str, Sequence[str], None] = "d4f9b2e61a08"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "photos" not in tables:
        return

    cols = {c["name"] for c in inspector.get_columns("photos")}
    if "thumb_storage_key" not in cols:
        op.add_column(
            "photos",
            sa.Column("thumb_storage_key", sa.String(length=255), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect = bind.dialect.name
    tables = set(inspector.get_table_names())
    if "photos" not in tables:
        return

    cols = {c["name"] for c in inspector.get_columns("photos")}
    if "thumb_storage_key" in cols:
        if dialect == "sqlite":
            with op.batch_alter_table("photos") as batch_op:
                batch_op.drop_column("thumb_storage_key")
        else:
            op.drop_column("photos", "thumb_storage_key")
