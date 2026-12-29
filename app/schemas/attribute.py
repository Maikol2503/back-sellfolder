from datetime import date, datetime
from decimal import Decimal
import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

AttributeEntityType = Literal["product", "folder", "sale"]
AttributeDataType = Literal["text", "number", "boolean", "date", "select"]

CODE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _normalize_slug_code(raw: str, field_label: str) -> str:
    cleaned = raw.strip().lower().replace(" ", "_")
    if not CODE_PATTERN.match(cleaned):
        raise ValueError(
            f"{field_label} debe contener solo letras minúsculas, números, guiones o guiones bajos."
        )
    return cleaned


class AttributeOptionCreate(BaseModel):
    value: str = Field(..., min_length=1, max_length=100)
    label: str = Field(..., min_length=1, max_length=120)
    position: int = Field(default=0, ge=0, le=10000)
    is_active: bool = True

    @field_validator("value")
    @classmethod
    def clean_value(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("El valor de la opción no puede estar vacío.")
        return cleaned

    @field_validator("label")
    @classmethod
    def clean_label(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("La etiqueta de la opción no puede estar vacía.")
        return cleaned


class AttributeOptionUpdate(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=120)
    position: Optional[int] = Field(default=None, ge=0, le=10000)
    is_active: Optional[bool] = None


class AttributeOptionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    attribute_id: str
    value: str
    label: str
    position: int
    is_active: bool


class AttributeDefinitionCreate(BaseModel):
    entity_type: AttributeEntityType = "product"
    code: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=100)
    data_type: AttributeDataType
    unit: Optional[str] = Field(default=None, max_length=24)
    is_required: bool = False
    is_filterable: bool = True
    position: int = Field(default=0, ge=0, le=10000)
    options: list[AttributeOptionCreate] = Field(default_factory=list)

    @field_validator("code")
    @classmethod
    def normalize_code(cls, value: str) -> str:
        return _normalize_slug_code(value, "El código del atributo")

    @field_validator("label")
    @classmethod
    def clean_label(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("La etiqueta del atributo no puede estar vacía.")
        return cleaned


class AttributeDefinitionUpdate(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=100)
    unit: Optional[str] = Field(default=None, max_length=24)
    is_required: Optional[bool] = None
    is_filterable: Optional[bool] = None
    position: Optional[int] = Field(default=None, ge=0, le=10000)


class AttributeDefinitionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    entity_type: AttributeEntityType
    code: str
    label: str
    data_type: AttributeDataType
    unit: Optional[str] = None
    is_required: bool
    is_filterable: bool
    position: int
    options: list[AttributeOptionRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class AttributeDefinitionListResponse(BaseModel):
    items: list[AttributeDefinitionRead]
    total: int


class ProductAttributeValueUpsert(BaseModel):
    attribute_id: Optional[str] = Field(default=None, max_length=36)
    attribute_code: Optional[str] = Field(default=None, max_length=64)
    option_id: Optional[str] = Field(default=None, max_length=36)
    option_value: Optional[str] = Field(default=None, max_length=100)
    value_text: Optional[str] = Field(default=None, max_length=255)
    value_number: Optional[Decimal] = None
    value_bool: Optional[bool] = None
    value_date: Optional[date] = None


class ProductAttributesBulkUpdateRequest(BaseModel):
    values: list[ProductAttributeValueUpsert] = Field(default_factory=list, max_length=100)


class ProductAttributeValueRead(BaseModel):
    id: str
    attribute_id: str
    attribute_code: str
    attribute_label: str
    data_type: AttributeDataType
    unit: Optional[str] = None
    option_id: Optional[str] = None
    option_value: Optional[str] = None
    option_label: Optional[str] = None
    value_text: Optional[str] = None
    value_number: Optional[Decimal] = None
    value_bool: Optional[bool] = None
    value_date: Optional[date] = None
    display_value: Optional[str] = None
