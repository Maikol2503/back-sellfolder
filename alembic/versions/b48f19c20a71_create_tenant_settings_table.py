"""create_tenant_settings_table

Revision ID: b48f19c20a71
Revises: 36edf5752378
Create Date: 2026-12-23 12:56:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b48f19c20a71'
down_revision: Union[str, Sequence[str], None] = '36edf5752378'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'tenant_settings',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('tenant_id', sa.String(length=36), nullable=False),
        sa.Column('image_optimization_enabled', sa.Boolean(), nullable=False),
        sa.Column('image_max_dimension_px', sa.Integer(), nullable=False),
        sa.Column('image_quality', sa.Integer(), nullable=False),
        sa.Column('image_output_format', sa.String(length=16), nullable=False),
        sa.Column('extra_settings', sa.Text(), nullable=True),
        sa.Column('updated_by_user_id', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['tenant_id'],
            ['tenants.id'],
            name=op.f('fk_tenant_settings_tenant_id_tenants'),
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['updated_by_user_id'],
            ['users.id'],
            name=op.f('fk_tenant_settings_updated_by_user_id_users'),
            ondelete='SET NULL',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_tenant_settings')),
    )
    op.create_index(
        op.f('ix_tenant_settings_tenant_id'),
        'tenant_settings',
        ['tenant_id'],
        unique=True,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_tenant_settings_tenant_id'), table_name='tenant_settings')
    op.drop_table('tenant_settings')
