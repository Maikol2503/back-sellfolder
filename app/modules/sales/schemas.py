from datetime import datetime
from decimal import Decimal
import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

SaleStatus = Literal["confirmed", "cancelled"]
SaleAttachmentKind = Literal["shipping_label", "item_reference", "package_evidence"]
SalePriceMode = Literal["split", "individual"]
ShipmentStatus = Literal[
    "awaiting_label",
    "pending_pack",
    "packed",
    "shipped",
    "delivered",
    "completed",
    "returning",
    "returned",
    "not_collected",
    "lost",
    "issue",
    "cancelled",
]

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def _clean_optional_http_url(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    lower = cleaned.lower()
    if not (lower.startswith("https://") or lower.startswith("http://")):
        raise ValueError("La URL de la etiqueta de envío debe comenzar con https:// o http://.")
    if len(cleaned) > 2000:
        raise ValueError("La URL de la etiqueta de envío es demasiado larga.")
    return cleaned


def _clean_optional_text(value: Optional[str], max_len: Optional[int] = None) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if max_len is not None and len(cleaned) > max_len:
        raise ValueError(f"No puede superar los {max_len} caracteres.")
    return cleaned


class SaleItemInput(BaseModel):
    sku: Optional[str] = Field(default=None, max_length=64)
    product_id: Optional[str] = None
    folder_id: Optional[str] = None
    product_code_snapshot: Optional[str] = Field(default=None, max_length=64)
    product_title_snapshot: Optional[str] = Field(default=None, max_length=200)
    unit_price: Optional[Decimal] = Field(
        default=None, ge=Decimal("0.00"), le=Decimal("99999999.99")
    )

    @field_validator("unit_price", mode="before")
    @classmethod
    def coerce_unit_price(cls, v):
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("sku")
    @classmethod
    def clean_sku(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=64)

    @field_validator("product_code_snapshot")
    @classmethod
    def clean_code_snap(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=64)

    @field_validator("product_title_snapshot")
    @classmethod
    def clean_title_snap(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=200)


class SaleItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    sale_id: str
    product_id: Optional[str] = None
    folder_id: Optional[str] = None
    product_code_snapshot: Optional[str] = None
    product_title_snapshot: Optional[str] = None
    unit_price: Decimal
    position: int = 0
    cover_photo_id: Optional[str] = None


class SaleCreate(BaseModel):
    sale_code: Optional[str] = Field(default=None, max_length=80)
    sku: Optional[str] = Field(default=None, max_length=64)
    is_external_product: Optional[bool] = None
    product_id: Optional[str] = None
    folder_id: Optional[str] = None
    product_code_snapshot: Optional[str] = Field(default=None, max_length=64)
    product_title_snapshot: Optional[str] = Field(default=None, max_length=200)
    items: Optional[list[SaleItemInput]] = Field(default=None, max_length=50)
    price_mode: Optional[SalePriceMode] = None
    marketplace_id: Optional[str] = None
    marketplace_name: Optional[str] = Field(default=None, max_length=80)
    seller_user_id: Optional[str] = None
    seller_name: Optional[str] = Field(default=None, max_length=120)
    sale_price: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0.00"), le=Decimal("99999999.99")
    )
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    sold_at: Optional[datetime] = None
    shipping_label_url: Optional[str] = None
    notes: Optional[str] = None

    @field_validator("sale_price", mode="before")
    @classmethod
    def default_sale_price(cls, v):
        if v is None:
            return Decimal("0.00")
        if isinstance(v, str) and not v.strip():
            return Decimal("0.00")
        return v

    @field_validator("sale_code")
    @classmethod
    def clean_sale_code(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=80)

    @field_validator("sku")
    @classmethod
    def clean_sku(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=64)

    @field_validator("seller_name")
    @classmethod
    def clean_seller_name(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=120)

    @field_validator("currency")
    @classmethod
    def clean_currency(cls, v: str) -> str:
        cleaned = v.strip().upper()
        if not _CURRENCY_RE.match(cleaned):
            raise ValueError("La divisa debe ser un código ISO de 3 letras (ej. EUR, USD).")
        return cleaned

    @field_validator("shipping_label_url")
    @classmethod
    def clean_shipping_label_url(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_http_url(v)

    @field_validator("product_code_snapshot")
    @classmethod
    def clean_product_code_snapshot(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=64)

    @field_validator("product_title_snapshot")
    @classmethod
    def clean_product_title_snapshot(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=200)

    @field_validator("marketplace_name")
    @classmethod
    def clean_marketplace_name(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=80)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v)


class SaleUpdate(BaseModel):
    sale_code: Optional[str] = Field(default=None, min_length=1, max_length=80)
    product_code_snapshot: Optional[str] = Field(default=None, max_length=64)
    product_title_snapshot: Optional[str] = Field(default=None, max_length=200)
    items: Optional[list[SaleItemInput]] = Field(default=None, max_length=50)
    price_mode: Optional[SalePriceMode] = None
    marketplace_id: Optional[str] = None
    marketplace_name: Optional[str] = Field(default=None, max_length=80)
    seller_user_id: Optional[str] = None
    sale_price: Optional[Decimal] = Field(default=None, ge=Decimal("0.00"), le=Decimal("99999999.99"))
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    sold_at: Optional[datetime] = None
    shipping_label_url: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[SaleStatus] = None
    shipment_status: Optional[ShipmentStatus] = None
    restore_product_available: Optional[bool] = None
    is_exported_excel: Optional[bool] = None

    @field_validator("sale_price", mode="before")
    @classmethod
    def coerce_sale_price_update(cls, v):
        if v is None:
            return Decimal("0.00")
        if isinstance(v, str) and not v.strip():
            return Decimal("0.00")
        return v

    @field_validator("sale_code")
    @classmethod
    def clean_sale_code(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("El código de venta no puede estar vacío.")
        return cleaned

    @field_validator("currency")
    @classmethod
    def clean_currency(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().upper()
        if not _CURRENCY_RE.match(cleaned):
            raise ValueError("La divisa debe ser un código ISO de 3 letras (ej. EUR, USD).")
        return cleaned

    @field_validator("shipping_label_url")
    @classmethod
    def clean_shipping_label_url(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_http_url(v)

    @field_validator("product_code_snapshot")
    @classmethod
    def clean_product_code_snapshot(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=64)

    @field_validator("product_title_snapshot")
    @classmethod
    def clean_product_title_snapshot(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=200)

    @field_validator("marketplace_name")
    @classmethod
    def clean_marketplace_name(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v, max_len=80)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional_text(v)


class SaleAttachmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    sale_id: str
    kind: SaleAttachmentKind
    original_filename: str
    mime_type: str
    size_bytes: int
    uploaded_by_user_id: Optional[str] = None
    created_at: datetime


class SaleAttachmentSignedUrlResponse(BaseModel):
    attachment_id: str
    sale_id: str
    kind: SaleAttachmentKind
    delivery: Literal["presigned", "proxy"]
    url: str
    expires_in: int
    expires_at: datetime
    mime_type: str
    original_filename: str


class SaleSummaryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    sale_code: str
    is_external_product: bool
    product_id: Optional[str] = None
    folder_id: Optional[str] = None
    product_code_snapshot: Optional[str] = None
    product_title_snapshot: Optional[str] = None
    marketplace_id: Optional[str] = None
    marketplace_name_snapshot: str
    seller_user_id: Optional[str] = None
    seller_name_snapshot: str
    sale_price: Decimal
    currency: str
    sold_at: datetime
    shipping_label_url: Optional[str] = None
    notes: Optional[str] = None
    status: str
    is_exported_excel: bool = False
    created_by_user_id: Optional[str] = None
    deleted_at: Optional[datetime] = None
    shipment_id: Optional[str] = None
    shipment_status: Optional[str] = None
    product_cover_photo_id: Optional[str] = None
    is_bundle: bool = False
    items: list[SaleItemRead] = Field(default_factory=list)
    attachments_count: int = 0
    attachments: list[SaleAttachmentRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class SaleDetailRead(SaleSummaryRead):
    pass


class SaleSkuLookupResponse(BaseModel):
    found: bool
    sku: str
    product_id: Optional[str] = None
    product_code: Optional[str] = None
    product_title: Optional[str] = None
    product_status: Optional[str] = None
    base_price: Optional[Decimal] = None
    cover_photo_id: Optional[str] = None
    has_active_sale: bool = False


class SaleListResponse(BaseModel):
    items: list[SaleSummaryRead]
    total: int
    limit: int
    offset: int
    has_more: bool
    next_cursor: Optional[str] = None
