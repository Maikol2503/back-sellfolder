from typing import Optional

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_owner, require_permission
from app.core.rate_limit import get_client_ip
from app.db.session import get_db
from app.schemas.attribute import (
    AttributeDefinitionCreate,
    AttributeDefinitionListResponse,
    AttributeDefinitionRead,
    AttributeDefinitionUpdate,
    AttributeEntityType,
    AttributeOptionCreate,
    AttributeOptionRead,
    AttributeOptionUpdate,
)
from app.services.attribute_service import AttributeService

router = APIRouter(prefix="/attributes", tags=["attributes"])


@router.get("", response_model=AttributeDefinitionListResponse)
def list_attribute_definitions(
    entity_type: Optional[AttributeEntityType] = Query(default=None),
    ctx: AuthContext = Depends(require_permission("catalog:view")),
    db: Session = Depends(get_db),
) -> AttributeDefinitionListResponse:
    """Lista los atributos dinámicos definidos en el espacio actual."""
    return AttributeService(db).list_definitions(ctx=ctx, entity_type=entity_type)


@router.post("", response_model=AttributeDefinitionRead, status_code=status.HTTP_201_CREATED)
def create_attribute_definition(
    payload: AttributeDefinitionCreate,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> AttributeDefinitionRead:
    """Crea una nueva definición de atributo dinámico (y sus opciones si es 'select')."""
    return AttributeService(db).create_definition(
        ctx=ctx,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.patch("/{attribute_id}", response_model=AttributeDefinitionRead)
def update_attribute_definition(
    attribute_id: str,
    payload: AttributeDefinitionUpdate,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> AttributeDefinitionRead:
    return AttributeService(db).update_definition(
        ctx=ctx,
        attribute_id=attribute_id,
        payload=payload,
        ip_address=get_client_ip(request),
    )


@router.delete("/{attribute_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_attribute_definition(
    attribute_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> Response:
    AttributeService(db).delete_definition(
        ctx=ctx,
        attribute_id=attribute_id,
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{attribute_id}/options",
    response_model=AttributeOptionRead,
    status_code=status.HTTP_201_CREATED,
)
def add_attribute_option(
    attribute_id: str,
    payload: AttributeOptionCreate,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> AttributeOptionRead:
    return AttributeService(db).add_option(
        ctx=ctx,
        attribute_id=attribute_id,
        payload=payload,
    )


@router.patch("/{attribute_id}/options/{option_id}", response_model=AttributeOptionRead)
def update_attribute_option(
    attribute_id: str,
    option_id: str,
    payload: AttributeOptionUpdate,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> AttributeOptionRead:
    return AttributeService(db).update_option(
        ctx=ctx,
        attribute_id=attribute_id,
        option_id=option_id,
        payload=payload,
    )


@router.delete("/{attribute_id}/options/{option_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_attribute_option(
    attribute_id: str,
    option_id: str,
    ctx: AuthContext = Depends(require_owner),
    db: Session = Depends(get_db),
) -> Response:
    AttributeService(db).delete_option(
        ctx=ctx,
        attribute_id=attribute_id,
        option_id=option_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
