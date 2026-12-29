from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.repositories.ai_prompt_template_repository import AiPromptTemplateRepository
from app.repositories.audit_repository import AuditRepository
from app.schemas.ai_template import (
    AiPromptTemplateCreate,
    AiPromptTemplateListResponse,
    AiPromptTemplateRead,
    AiPromptTemplateUpdate,
)


class AiPromptTemplateService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = AiPromptTemplateRepository(db)
        self.audit = AuditRepository(db)

    def list_templates(
        self,
        ctx: AuthContext,
        only_active: bool = False,
    ) -> AiPromptTemplateListResponse:
        rows = self.repo.list_for_tenant(ctx.tenant.id, only_active=False)
        if not rows:
            self.repo.ensure_default_template(ctx.tenant.id)
            self.db.commit()
        rows = self.repo.list_for_tenant(ctx.tenant.id, only_active=only_active)
        return AiPromptTemplateListResponse(
            items=[AiPromptTemplateRead.model_validate(r) for r in rows],
            total=len(rows),
        )

    def create_template(
        self,
        ctx: AuthContext,
        payload: AiPromptTemplateCreate,
        ip_address: Optional[str] = None,
    ) -> AiPromptTemplateRead:
        existing = self.repo.list_for_tenant(ctx.tenant.id, only_active=True)
        effective_default = payload.is_default or (not existing and payload.is_active)
        if effective_default and not payload.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Una plantilla por defecto debe estar activa.",
            )

        tpl = self.repo.create(
            tenant_id=ctx.tenant.id,
            name=payload.name,
            channel_type=payload.channel_type,
            prompt_text=payload.prompt_text,
            is_default=effective_default,
            is_active=payload.is_active,
            updated_by_user_id=ctx.user.id,
        )
        self.audit.log(
            action="AI_TEMPLATE_CREATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="ai_prompt_template",
            entity_id=tpl.id,
            details={
                "name": tpl.name,
                "channel_type": tpl.channel_type,
                "is_default": tpl.is_default,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.refresh(tpl)
        return AiPromptTemplateRead.model_validate(tpl)

    def update_template(
        self,
        ctx: AuthContext,
        template_id: str,
        payload: AiPromptTemplateUpdate,
        ip_address: Optional[str] = None,
    ) -> AiPromptTemplateRead:
        tpl = self.repo.get_by_id(ctx.tenant.id, template_id)
        if tpl is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Plantilla de IA no encontrada en este espacio.",
            )

        fields_set = payload.model_fields_set
        next_active = payload.is_active if ("is_active" in fields_set and payload.is_active is not None) else tpl.is_active
        next_default = payload.is_default if ("is_default" in fields_set and payload.is_default is not None) else tpl.is_default

        if next_default and not next_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No puedes marcar como por defecto una plantilla inactiva.",
            )

        if "name" in fields_set and payload.name is not None:
            tpl.name = payload.name.strip()
        if "channel_type" in fields_set and payload.channel_type is not None:
            tpl.channel_type = payload.channel_type.strip().lower()
        if "prompt_text" in fields_set and payload.prompt_text is not None:
            tpl.prompt_text = payload.prompt_text.strip()

        if next_default:
            self.repo.clear_default_for_tenant(ctx.tenant.id, exclude_id=tpl.id)

        tpl.is_active = next_active
        tpl.is_default = next_default
        tpl.updated_by_user_id = ctx.user.id

        self.audit.log(
            action="AI_TEMPLATE_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="ai_prompt_template",
            entity_id=tpl.id,
            details={
                "name": tpl.name,
                "channel_type": tpl.channel_type,
                "is_default": tpl.is_default,
                "is_active": tpl.is_active,
            },
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.refresh(tpl)
        return AiPromptTemplateRead.model_validate(tpl)

    def delete_template(
        self,
        ctx: AuthContext,
        template_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        tpl = self.repo.get_by_id(ctx.tenant.id, template_id)
        if tpl is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Plantilla de IA no encontrada en este espacio.",
            )

        was_default = tpl.is_default
        name = tpl.name
        self.db.delete(tpl)
        self.db.flush()

        if was_default:
            remaining = self.repo.list_for_tenant(ctx.tenant.id, only_active=True)
            if remaining:
                remaining[0].is_default = True

        self.audit.log(
            action="AI_TEMPLATE_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="ai_prompt_template",
            entity_id=template_id,
            details={"name": name},
            ip_address=ip_address,
        )
        self.db.commit()
