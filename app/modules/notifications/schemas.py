from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict

NotificationEntityType = Literal["product", "sale", "shipment"]
NotificationEventType = Literal[
    "PRODUCT_SOLD",
    "PRODUCT_DELETED",
    "SALE_REGISTERED",
    "SHIPMENT_PACKED",
    "SHIPMENT_SHIPPED",
]


class NotificationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    entity_type: str = "product"
    product_id: Optional[str] = None
    sale_id: Optional[str] = None
    shipment_id: Optional[str] = None
    event_type: str
    title: str
    message: str
    reference_code: Optional[str] = None
    reference_title: Optional[str] = None
    reference_subtitle: Optional[str] = None
    product_code: Optional[str] = None
    product_name: Optional[str] = None
    folder_number: Optional[int] = None
    actor_name: Optional[str] = None
    cover_photo_id: Optional[str] = None
    thumbnail_data_url: Optional[str] = None
    is_read: bool
    read_at: Optional[datetime] = None
    created_at: datetime


class NotificationListResponse(BaseModel):
    items: list[NotificationRead]
    total: int
    unread_count: int
    limit: int
    offset: int
    has_more: bool


class UnreadCountResponse(BaseModel):
    unread_count: int


class MarkAllReadResponse(BaseModel):
    marked_count: int


class VapidPublicKeyResponse(BaseModel):
    public_key: Optional[str] = None


class PushSubscriptionKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscriptionCreate(BaseModel):
    endpoint: str
    keys: PushSubscriptionKeys


class PushSubscriptionDelete(BaseModel):
    endpoint: str
