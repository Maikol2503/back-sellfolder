from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict


class AuditActorRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    full_name: str
    email: str


class AuditLogRead(BaseModel):
    id: str
    action: str
    entity_type: Optional[str]
    entity_id: Optional[str]
    details: Optional[dict[str, Any]]
    ip_address: Optional[str]
    actor: Optional[AuditActorRead]
    created_at: datetime


class AuditLogListResponse(BaseModel):
    items: list[AuditLogRead]
    total: int
    limit: int
    offset: int
    has_more: bool
