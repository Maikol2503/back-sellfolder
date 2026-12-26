"""allow_permanent_unlimited_invitations

Revision ID: b7e5c3a91d20
Revises: a24c9e18b7d4
Create Date: 2026-12-25 21:52:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7e5c3a91d20'
down_revision: Union[str, Sequence[str], None] = 'a24c9e18b7d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Permite `expires_at = NULL` y `max_uses = NULL` para enlaces siempre activos."""
    op.alter_column(
        'tenant_invitations',
        'expires_at',
        existing_type=sa.DateTime(timezone=True),
        nullable=True,
    )
    op.alter_column(
        'tenant_invitations',
        'max_uses',
        existing_type=sa.Integer(),
        nullable=True,
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE tenant_invitations SET max_uses = 1 WHERE max_uses IS NULL"
        )
    )
    op.execute(
        sa.text(
            "UPDATE tenant_invitations SET expires_at = created_at WHERE expires_at IS NULL"
        )
    )
    op.alter_column(
        'tenant_invitations',
        'max_uses',
        existing_type=sa.Integer(),
        nullable=False,
    )
    op.alter_column(
        'tenant_invitations',
        'expires_at',
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
    )
