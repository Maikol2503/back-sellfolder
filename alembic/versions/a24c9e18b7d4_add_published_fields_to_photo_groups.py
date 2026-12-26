"""add_published_fields_to_photo_groups

Revision ID: a24c9e18b7d4
Revises: f3b9d2c84a15
Create Date: 2026-12-25 17:02:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a24c9e18b7d4'
down_revision: Union[str, Sequence[str], None] = 'f3b9d2c84a15'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Añade columnas `is_published` y `published_at` a `photo_groups`."""
    op.add_column(
        'photo_groups',
        sa.Column(
            'is_published',
            sa.Boolean(),
            nullable=False,
            server_default=sa.text('0'),
        ),
    )
    op.add_column(
        'photo_groups',
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        op.f('ix_photo_groups_is_published'),
        'photo_groups',
        ['is_published'],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f('ix_photo_groups_is_published'), table_name='photo_groups')
    op.drop_column('photo_groups', 'published_at')
    op.drop_column('photo_groups', 'is_published')
