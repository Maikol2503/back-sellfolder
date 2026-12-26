"""convert_all_tables_to_utf8mb4

Revision ID: e8a4c1d92f73
Revises: d5f2a8b14e09
Create Date: 2026-12-25 16:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e8a4c1d92f73'
down_revision: Union[str, Sequence[str], None] = 'd5f2a8b14e09'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = (
    "alembic_version",
    "tenants",
    "users",
    "tenant_members",
    "refresh_tokens",
    "tenant_invitations",
    "garments",
    "photo_groups",
    "photos",
    "audit_logs",
    "tenant_settings",
    "notifications",
)


def upgrade() -> None:
    """Convierte la base de datos y todas las tablas MySQL a utf8mb4 para soportar emojis y Unicode."""
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return

    db_name = bind.scalar(sa.text("SELECT DATABASE()"))
    if db_name:
        op.execute(
            sa.text(
                f"ALTER DATABASE `{db_name}` CHARACTER SET = utf8mb4 COLLATE = utf8mb4_unicode_ci"
            )
        )

    op.execute(sa.text("SET FOREIGN_KEY_CHECKS = 0"))
    try:
        for table_name in _TABLES:
            op.execute(
                sa.text(
                    f"ALTER TABLE `{table_name}` CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
    finally:
        op.execute(sa.text("SET FOREIGN_KEY_CHECKS = 1"))


def downgrade() -> None:
    """No-op: utf8mb4 es retrocompatible con utf8mb3/ascii sin pérdida de datos."""
    pass
