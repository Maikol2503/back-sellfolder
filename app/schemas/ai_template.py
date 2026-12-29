from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AiPromptTemplateCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    channel_type: str = Field(default="vinted", min_length=2, max_length=40)
    prompt_text: str = Field(..., min_length=20, max_length=25000)
    is_default: bool = False
    is_active: bool = True

    @field_validator("name", "channel_type", "prompt_text")
    @classmethod
    def strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("El campo no puede estar vacío.")
        return cleaned


class AiPromptTemplateUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    channel_type: Optional[str] = Field(default=None, min_length=2, max_length=40)
    prompt_text: Optional[str] = Field(default=None, min_length=20, max_length=25000)
    is_default: Optional[bool] = None
    is_active: Optional[bool] = None


class AiPromptTemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    name: str
    channel_type: str
    prompt_text: str
    is_default: bool
    is_active: bool
    updated_by_user_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class AiPromptTemplateListResponse(BaseModel):
    items: list[AiPromptTemplateRead]
    total: int
