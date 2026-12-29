from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.ai_defaults import DEFAULT_VINTED_AI_PROMPT
from app.models.ai_prompt_template import AiPromptTemplate
from app.repositories.tenant_settings_repository import TenantSettingsRepository


class AiPromptTemplateRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_for_tenant(
        self,
        tenant_id: str,
        only_active: bool = False,
    ) -> list[AiPromptTemplate]:
        stmt = select(AiPromptTemplate).where(AiPromptTemplate.tenant_id == tenant_id)
        if only_active:
            stmt = stmt.where(AiPromptTemplate.is_active.is_(True))
        stmt = stmt.order_by(
            AiPromptTemplate.is_default.desc(),
            AiPromptTemplate.created_at.asc(),
        )
        return list(self.db.scalars(stmt).all())

    def get_by_id(
        self,
        tenant_id: str,
        template_id: str,
    ) -> Optional[AiPromptTemplate]:
        stmt = select(AiPromptTemplate).where(
            AiPromptTemplate.id == template_id,
            AiPromptTemplate.tenant_id == tenant_id,
        )
        return self.db.scalar(stmt)

    def get_default_active(self, tenant_id: str) -> Optional[AiPromptTemplate]:
        stmt = (
            select(AiPromptTemplate)
            .where(
                AiPromptTemplate.tenant_id == tenant_id,
                AiPromptTemplate.is_active.is_(True),
                AiPromptTemplate.is_default.is_(True),
            )
            .limit(1)
        )
        return self.db.scalar(stmt)

    def clear_default_for_tenant(
        self,
        tenant_id: str,
        exclude_id: Optional[str] = None,
    ) -> None:
        conds = [
            AiPromptTemplate.tenant_id == tenant_id,
            AiPromptTemplate.is_default.is_(True),
        ]
        if exclude_id is not None:
            conds.append(AiPromptTemplate.id != exclude_id)
        self.db.execute(update(AiPromptTemplate).where(*conds).values(is_default=False))

    def ensure_default_template(
        self,
        tenant_id: str,
        updated_by_user_id: Optional[str] = None,
    ) -> AiPromptTemplate:
        """Garantiza que la tienda tenga al menos una plantilla activa por defecto."""
        existing_default = self.get_default_active(tenant_id)
        if existing_default is not None:
            return existing_default

        all_rows = self.list_for_tenant(tenant_id, only_active=True)
        if all_rows:
            all_rows[0].is_default = True
            self.db.flush()
            return all_rows[0]

        cfg = TenantSettingsRepository(self.db).get_by_tenant_id(tenant_id)
        custom = (cfg.ai_custom_prompt or "").strip() if cfg is not None else ""
        prompt_text = custom if custom else DEFAULT_VINTED_AI_PROMPT
        name = "Plantilla personalizada" if custom else "Vinted (Por defecto)"

        tpl = AiPromptTemplate(
            tenant_id=tenant_id,
            name=name,
            channel_type="vinted",
            prompt_text=prompt_text,
            is_default=True,
            is_active=True,
            updated_by_user_id=updated_by_user_id or (cfg.updated_by_user_id if cfg else None),
        )
        self.db.add(tpl)
        self.db.flush()
        return tpl

    def create(
        self,
        tenant_id: str,
        name: str,
        channel_type: str,
        prompt_text: str,
        is_default: bool = False,
        is_active: bool = True,
        updated_by_user_id: Optional[str] = None,
    ) -> AiPromptTemplate:
        if is_default:
            self.clear_default_for_tenant(tenant_id)
        tpl = AiPromptTemplate(
            tenant_id=tenant_id,
            name=name.strip(),
            channel_type=channel_type.strip().lower(),
            prompt_text=prompt_text.strip(),
            is_default=is_default,
            is_active=is_active,
            updated_by_user_id=updated_by_user_id,
        )
        self.db.add(tpl)
        self.db.flush()
        return tpl
