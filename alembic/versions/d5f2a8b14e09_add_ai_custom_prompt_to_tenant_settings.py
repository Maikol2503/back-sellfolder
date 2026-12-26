"""add_ai_custom_prompt_to_tenant_settings

Revision ID: d5f2a8b14e09
Revises: c91d4a7e3f12
Create Date: 2026-12-25 16:18:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd5f2a8b14e09'
down_revision: Union[str, Sequence[str], None] = 'c91d4a7e3f12'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'tenant_settings',
        sa.Column('ai_custom_prompt', sa.Text(), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('tenant_settings', 'ai_custom_prompt')
