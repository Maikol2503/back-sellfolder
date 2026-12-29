from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.modules.sales.schemas import SaleAttachmentRead

ShipmentStatus = Literal[
    "awaiting_label",
    "pending_pack",
    "packed",
    "shipped",
    "issue",
    "cancelled",
]


def _clean_optional(value: Optional[str], max_len: Optional[int] = None) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if max_len is not None and len(cleaned) > max_len:
        raise ValueError(f"No puede superar los {max_len} caracteres.")
    return cleaned


class ShipmentUpdate(BaseModel):
    status: Optional[ShipmentStatus] = None
    carrier_id: Optional[str] = None
    tracking_number: Optional[str] = Field(default=None, max_length=120)
    packer_notes: Optional[str] = None
    assigned_packer_user_id: Optional[str] = None

    @field_validator("tracking_number")
    @classmethod
    def clean_tracking_number(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional(v, max_len=120)

    @field_validator("packer_notes")
    @classmethod
    def clean_packer_notes(cls, v: Optional[str]) -> Optional[str]:
        return _clean_optional(v)


class ShipmentQueueItemRead(BaseModel):
    id: str
    tenant_id: str
    sale_id: str
    status: ShipmentStatus
    carrier_id: Optional[str] = None
    carrier_name: Optional[str] = None
    tracking_number: Optional[str] = None
    tracking_url: Optional[str] = None
    packer_notes: Optional[str] = None
    assigned_packer_user_id: Optional[str] = None
    assigned_packer_name: Optional[str] = None
    packed_by_user_id: Optional[str] = None
    packed_by_name: Optional[str] = None
    packed_at: Optional[datetime] = None
    shipped_by_user_id: Optional[str] = None
    shipped_by_name: Optional[str] = None
    shipped_at: Optional[datetime] = None
    label_printed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    # Datos de la venta y referencia visual para la cola del empaquetador
    sale_code: str
    is_external_product: bool
    product_id: Optional[str] = None
    folder_id: Optional[str] = None
    product_code_snapshot: Optional[str] = None
    product_title_snapshot: Optional[str] = None
    marketplace_name_snapshot: str
    seller_name_snapshot: str
    sale_price: Decimal
    currency: str
    sold_at: datetime
    shipping_label_url: Optional[str] = None
    sale_notes: Optional[str] = None
    product_cover_photo_id: Optional[str] = None
    attachments: list[SaleAttachmentRead] = Field(default_factory=list)


class ShipmentListResponse(BaseModel):
    items: list[ShipmentQueueItemRead]
    total: int
    counts_by_status: dict[str, int]
    limit: int
    offset: int
    has_more: bool
    next_cursor: Optional[str] = None
