from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.schemas.auth import AuthResponse

ImageOutputFormat = Literal["jpeg", "webp", "original"]


class TenantSettingsRead(BaseModel):
    tenant_id: str
    store_name: str
    image_optimization_enabled: bool
    image_max_dimension_px: int
    image_quality: int
    image_output_format: ImageOutputFormat
    ai_prompt: str
    default_ai_prompt: str
    is_default_ai_prompt: bool
    extra_settings: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime


class UpdateTenantSettingsRequest(BaseModel):
    store_name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    image_optimization_enabled: Optional[bool] = None
    image_max_dimension_px: Optional[int] = Field(default=None, ge=0, le=6000)
    image_quality: Optional[int] = Field(default=None, ge=55, le=98)
    image_output_format: Optional[ImageOutputFormat] = None
    ai_custom_prompt: Optional[str] = Field(default=None, max_length=25000)
    reset_ai_prompt_to_default: Optional[bool] = None
    extra_settings: Optional[dict[str, Any]] = None

    @field_validator("image_max_dimension_px")
    @classmethod
    def validate_max_dimension(cls, value: Optional[int]) -> Optional[int]:
        if value is not None and value != 0 and value < 800:
            raise ValueError("La resolución máxima debe ser 0 (original) o al menos 800 px.")
        return value


class ImageOptimizationTestResponse(BaseModel):
    original_filename: str
    original_size_bytes: int
    optimized_size_bytes: int
    saved_bytes: int
    savings_percent: float
    original_width: int
    original_height: int
    optimized_width: int
    optimized_height: int
    output_mime_type: str
    output_extension: str
    preview_data_url: str


class DeleteWorkspaceResponse(BaseModel):
    deleted_tenant_id: str
    switched_auth: Optional[AuthResponse] = None
