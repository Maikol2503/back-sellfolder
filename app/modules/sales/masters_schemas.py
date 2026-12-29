from datetime import datetime
from decimal import Decimal
import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
MASTER_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _validate_optional_code(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if not MASTER_CODE_RE.match(cleaned):
        raise ValueError(
            "El código solo puede contener minúsculas, números, guiones y guiones bajos."
        )
    return cleaned


def _validate_optional_color_hex(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not HEX_COLOR_RE.match(cleaned):
        raise ValueError("El color debe tener formato hexadecimal #RRGGBB (ej. #09B1BA).")
    return cleaned.upper()


def _validate_optional_tracking_url(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    lower = cleaned.lower()
    if not (lower.startswith("https://") or lower.startswith("http://")):
        raise ValueError("La plantilla de tracking debe comenzar con https:// o http://.")
    if len(cleaned) > 500:
        raise ValueError("La plantilla de tracking no puede superar los 500 caracteres.")
    return cleaned


# --- Marketplaces ---


class TenantMarketplaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    code: Optional[str] = Field(default=None, max_length=64)
    color_hex: Optional[str] = Field(default=None, max_length=7)
    default_commission_pct: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"), le=Decimal("100.00"))
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("El nombre del marketplace no puede estar vacío.")
        return cleaned

    @field_validator("code")
    @classmethod
    def clean_code(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_code(v)

    @field_validator("color_hex")
    @classmethod
    def clean_color_hex(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_color_hex(v)


class TenantMarketplaceUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    code: Optional[str] = Field(default=None, max_length=64)
    color_hex: Optional[str] = Field(default=None, max_length=7)
    default_commission_pct: Optional[Decimal] = Field(
        default=None,
        ge=Decimal("0.00"),
        le=Decimal("100.00"),
    )
    is_active: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("El nombre del marketplace no puede estar vacío.")
        return cleaned

    @field_validator("code")
    @classmethod
    def clean_code(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_code(v)

    @field_validator("color_hex")
    @classmethod
    def clean_color_hex(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_color_hex(v)


class TenantMarketplaceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    name: str
    code: str
    color_hex: Optional[str] = None
    default_commission_pct: Decimal
    is_active: bool
    created_at: datetime
    updated_at: datetime


class TenantMarketplaceListResponse(BaseModel):
    items: list[TenantMarketplaceRead]
    total: int


# --- Carriers ---


class TenantCarrierCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    code: Optional[str] = Field(default=None, max_length=64)
    tracking_url_template: Optional[str] = Field(default=None, max_length=500)
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("El nombre del transportista no puede estar vacío.")
        return cleaned

    @field_validator("code")
    @classmethod
    def clean_code(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_code(v)

    @field_validator("tracking_url_template")
    @classmethod
    def clean_tracking_url(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_tracking_url(v)


class TenantCarrierUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    code: Optional[str] = Field(default=None, max_length=64)
    tracking_url_template: Optional[str] = Field(default=None, max_length=500)
    is_active: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("El nombre del transportista no puede estar vacío.")
        return cleaned

    @field_validator("code")
    @classmethod
    def clean_code(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_code(v)

    @field_validator("tracking_url_template")
    @classmethod
    def clean_tracking_url(cls, v: Optional[str]) -> Optional[str]:
        return _validate_optional_tracking_url(v)


class TenantCarrierRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    name: str
    code: str
    tracking_url_template: Optional[str] = None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class TenantCarrierListResponse(BaseModel):
    items: list[TenantCarrierRead]
    total: int
