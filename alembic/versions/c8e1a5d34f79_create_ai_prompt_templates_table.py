"""create_ai_prompt_templates_table

Revision ID: c8e1a5d34f79
Revises: b1d6e3a89c42
Create Date: 2026-12-29 18:50:00.000000

"""
from datetime import datetime, timezone
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa

from app.core.ai_defaults import DEFAULT_VINTED_AI_PROMPT


revision: str = "c8e1a5d34f79"
down_revision: Union[str, Sequence[str], None] = "b1d6e3a89c42"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "ai_prompt_templates" not in tables:
        op.create_table(
            "ai_prompt_templates",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.String(length=36), nullable=False),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("channel_type", sa.String(length=40), nullable=False),
            sa.Column("prompt_text", sa.Text(), nullable=False),
            sa.Column("is_default", sa.Boolean(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("updated_by_user_id", sa.String(length=36), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_id"],
                ["tenants.id"],
                name=op.f("fk_ai_prompt_templates_tenant_id_tenants"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["updated_by_user_id"],
                ["users.id"],
                name=op.f("fk_ai_prompt_templates_updated_by_user_id_users"),
                ondelete="SET NULL",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_prompt_templates")),
        )
        op.create_index(
            op.f("ix_ai_prompt_templates_tenant_id"),
            "ai_prompt_templates",
            ["tenant_id"],
            unique=False,
        )
        op.create_index(
            "ix_ai_prompt_templates_tenant_active_default",
            "ai_prompt_templates",
            ["tenant_id", "is_active", "is_default"],
            unique=False,
        )

    # Migrar tenant_settings.ai_custom_prompt (y defaults por tienda) de forma idempotente
    if "tenants" not in tables:
        return

    existing_tenant_ids = {
        row[0]
        for row in bind.execute(
            sa.text("SELECT DISTINCT tenant_id FROM ai_prompt_templates")
        ).fetchall()
    }

    settings_by_tenant: dict[str, tuple[Union[str, None], Union[str, None]]] = {}
    if "tenant_settings" in tables:
        ts_cols = {c["name"] for c in inspector.get_columns("tenant_settings")}
        if {"tenant_id", "ai_custom_prompt"}.issubset(ts_cols):
            has_updated_by = "updated_by_user_id" in ts_cols
            sql = (
                "SELECT tenant_id, ai_custom_prompt, updated_by_user_id FROM tenant_settings"
                if has_updated_by
                else "SELECT tenant_id, ai_custom_prompt, NULL FROM tenant_settings"
            )
            for tid, custom_prompt, updated_by in bind.execute(sa.text(sql)).fetchall():
                settings_by_tenant[tid] = (custom_prompt, updated_by)

    tenant_ids = [
        row[0] for row in bind.execute(sa.text("SELECT id FROM tenants")).fetchall()
    ]
    now = datetime.now(timezone.utc)
    rows_to_insert: list[dict[str, object]] = []

    for tid in tenant_ids:
        if tid in existing_tenant_ids:
            continue
        custom_prompt, updated_by = settings_by_tenant.get(tid, (None, None))
        cleaned = (custom_prompt or "").strip()
        rows_to_insert.append(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tid,
                "name": "Plantilla personalizada" if cleaned else "Vinted (Por defecto)",
                "channel_type": "vinted",
                "prompt_text": cleaned if cleaned else DEFAULT_VINTED_AI_PROMPT,
                "is_default": True,
                "is_active": True,
                "updated_by_user_id": updated_by,
                "created_at": now,
                "updated_at": now,
            }
        )

    if rows_to_insert:
        bind.execute(
            sa.text(
                "INSERT INTO ai_prompt_templates "
                "(id, tenant_id, name, channel_type, prompt_text, is_default, is_active, "
                "updated_by_user_id, created_at, updated_at) "
                "VALUES (:id, :tenant_id, :name, :channel_type, :prompt_text, :is_default, "
                ":is_active, :updated_by_user_id, :created_at, :updated_at)"
            ),
            rows_to_insert,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "ai_prompt_templates" in tables:
        op.drop_table("ai_prompt_templates")
