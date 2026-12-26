"""add thumbnail snapshot to notifications

Revision ID: c4d8e2a19b03
Revises: b7e5c3a91d20
Create Date: 2026-12-26 12:06:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c4d8e2a19b03"
down_revision: Union[str, None] = "b7e5c3a91d20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "notifications",
        sa.Column("cover_photo_id", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "notifications",
        sa.Column("thumbnail_data_url", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("notifications", "thumbnail_data_url")
    op.drop_column("notifications", "cover_photo_id")
