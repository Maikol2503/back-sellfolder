"""separate_product_code_from_group_titles

Revision ID: f3b9d2c84a15
Revises: e8a4c1d92f73
Create Date: 2026-12-25 16:56:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f3b9d2c84a15'
down_revision: Union[str, Sequence[str], None] = 'e8a4c1d92f73'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """
    Separa el identificador del producto (`garments.code`) del título de anuncio
    por grupo (`photo_groups.title`):
    1. Si algún Grupo 1 tenía `title` vacío pero su producto tenía un título real en `garments.name`,
       lo preserva copiándolo a `photo_groups.title` del Grupo 1.
    2. Hace `garments.name` NULLable.
    3. Limpia `garments.name = NULL` para que el producto se identifique exclusivamente por `code`.
    """
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        op.execute(
            sa.text(
                """
                UPDATE photo_groups pg
                INNER JOIN garments g ON g.id = pg.garment_id
                SET pg.title = g.name
                WHERE pg.group_number = 1
                  AND (pg.title IS NULL OR pg.title = '')
                  AND g.name IS NOT NULL
                  AND g.name NOT IN ('', 'Prenda sin título', 'Producto sin título')
                  AND g.name NOT LIKE 'Producto #%'
                """
            )
        )

    op.alter_column(
        'garments',
        'name',
        existing_type=sa.String(length=160),
        nullable=True,
    )

    op.execute(sa.text("UPDATE garments SET name = NULL"))


def downgrade() -> None:
    op.execute(sa.text("UPDATE garments SET name = 'Producto sin título' WHERE name IS NULL"))
    op.alter_column(
        'garments',
        'name',
        existing_type=sa.String(length=160),
        nullable=False,
    )
