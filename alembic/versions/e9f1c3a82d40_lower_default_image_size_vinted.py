"""lower default image size to vinted style (~60-100 kb)

Revision ID: e9f1c3a82d40
Revises: c4d8e2a19b03
Create Date: 2026-12-26 17:07:00.000000

"""
from typing import Sequence, Union

from alembic import op

revision: str = "e9f1c3a82d40"
down_revision: Union[str, None] = "c4d8e2a19b03"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE tenant_settings "
        "SET image_max_dimension_px = 1080, image_quality = 76 "
        "WHERE image_max_dimension_px = 2048 AND image_quality = 88"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE tenant_settings "
        "SET image_max_dimension_px = 2048, image_quality = 88 "
        "WHERE image_max_dimension_px = 1080 AND image_quality = 76"
    )
