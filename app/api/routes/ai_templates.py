from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_owner, require_permission
from app.core.rate_limit import get_client_ip
from app.db.session import get_db
from app.schemas.ai_template import (
    AiPromptTemplateCreate,
    AiPromptTemplateListResponse,
    AiPromptTemplateRead,
    AiPromptTemplateUpdate,
)
from app.services.ai_prompt_template_service import AiPromptTemplateService

router = APIRouter(prefix="/ai-templates", tags=["ai-templates"])


@router.get("", response_model=AiPromptTemplateListResponse)
def list_ai_prompt_templates(
    only_active: bool = Query(default=False),
    ctx: AuthContext = Depends(require_permission("catalog:view")),
    db: Session = Depends(get_db),
) -> AiPromptTemplateListResponse:
    """Lista las plantillas de prompt de IA (Gemini) del espacio actual."""
    return AiPromptTemplateService(db).list_templates(ctx=ctx, only_active=only_active)


@router.post("", response_model=AiPromptTemplateRead, status_code=status.HTTP_201_CREATED)
def create_ai_prompt_template(
    payload: AiPromptTemplateCreate,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> AiPromptTemplateRead:
    """Crea una nueva plantilla de prompt para un canal/estilo específico de la tienda."""
    return AiPromptTemplateService(db).create_template(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.patch("/{template_id}", response_model=AiPromptTemplateRead)
def update_ai_prompt_template(
    template_id: str,
    payload: AiPromptTemplateUpdate,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> AiPromptTemplateRead:
    return AiPromptTemplateService(db).update_template(
        ctx=ctx,
        template_id=template_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ai_prompt_template(
    template_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> Response:
    AiPromptTemplateService(db).delete_template(
        ctx=ctx,
        template_id=template_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
