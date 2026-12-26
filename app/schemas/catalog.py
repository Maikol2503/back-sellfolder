from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

GarmentStatus = Literal["available", "sold", "archived"]


class CreateGarmentRequest(BaseModel):
    """Permite subir primero solo las fotos (SKU opcional y textos opcionales para IA)."""

    code: Optional[str] = Field(default=None, max_length=50)
    name: Optional[str] = Field(default=None, max_length=160)
    description: Optional[str] = Field(default=None, max_length=5000)
    size: Optional[str] = Field(default=None, max_length=40)
    brand: Optional[str] = Field(default=None, max_length=80)
    base_price: Optional[Decimal] = Field(
        default=None,
        ge=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
    )
    notes: Optional[str] = Field(default=None, max_length=2000)


class UpdateGarmentRequest(BaseModel):
    code: Optional[str] = Field(default=None, max_length=50)
    name: Optional[str] = Field(default=None, max_length=160)
    description: Optional[str] = Field(default=None, max_length=5000)
    size: Optional[str] = Field(default=None, max_length=40)
    brand: Optional[str] = Field(default=None, max_length=80)
    base_price: Optional[Decimal] = Field(
        default=None,
        ge=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
    )
    notes: Optional[str] = Field(default=None, max_length=2000)
    status: Optional[GarmentStatus] = None


class UpdateGarmentStatusRequest(BaseModel):
    status: GarmentStatus


class CreatePhotoGroupRequest(BaseModel):
    """Título, descripción y precio son opcionales al subir fotos (los podrá completar la IA después)."""

    label: Optional[str] = Field(default=None, max_length=100)
    title: Optional[str] = Field(default="", max_length=180)
    description: Optional[str] = Field(default="", max_length=5000)
    price: Optional[Decimal] = Field(
        default=Decimal("0.00"),
        ge=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
    )


class UpdatePhotoGroupRequest(BaseModel):
    label: Optional[str] = Field(default=None, max_length=100)
    title: Optional[str] = Field(default=None, max_length=180)
    description: Optional[str] = Field(default=None, max_length=5000)
    price: Optional[Decimal] = Field(
        default=None,
        ge=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
    )


class TakePhotoGroupRequest(BaseModel):
    note: Optional[str] = Field(default=None, max_length=200)


class PublishPhotoGroupRequest(BaseModel):
    is_published: bool


class ReorderPhotosRequest(BaseModel):
    photo_ids: list[str] = Field(..., min_length=1, max_length=60)


class BulkPhotosActionRequest(BaseModel):
    photo_ids: list[str] = Field(..., min_length=1, max_length=200)


class BulkPhotosActionResponse(BaseModel):
    processed_count: int


class MovePhotosRequest(BaseModel):
    garment_id: str = Field(..., min_length=10, max_length=36)
    photo_ids: list[str] = Field(..., min_length=1, max_length=60)
    target_group_id: Optional[str] = Field(default=None, max_length=36)


class PhotoRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    garment_id: str
    group_id: Optional[str] = None
    garment_code: Optional[str] = None
    group_number: Optional[int] = None
    original_filename: str
    mime_type: str
    file_size_bytes: int
    width: int
    height: int
    position: int
    deleted_at: Optional[datetime]
    created_at: datetime


class TakenByUserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    full_name: str
    email: str


class PhotoGroupRead(BaseModel):
    id: str
    garment_id: str
    group_number: int
    label: Optional[str]
    title: str
    description: str
    price: Decimal
    is_taken: bool
    taken_by: Optional[TakenByUserRead]
    taken_at: Optional[datetime]
    taken_note: Optional[str]
    times_taken: int
    is_published: bool = False
    published_at: Optional[datetime] = None
    photos_count: int
    photos: list[PhotoRead]
    deleted_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime


class GarmentSummaryRead(BaseModel):
    id: str
    code: Optional[str] = None
    name: Optional[str] = None
    size: Optional[str]
    brand: Optional[str]
    base_price: Optional[Decimal]
    status: GarmentStatus
    total_groups_count: int
    available_groups_count: int
    loose_photos_count: int = 0
    cover_photo_id: Optional[str] = None
    taken_by_names: list[str] = []
    deleted_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime


class GarmentDetailRead(GarmentSummaryRead):
    description: Optional[str] = None
    notes: Optional[str]
    loose_photos: list[PhotoRead] = []
    groups: list[PhotoGroupRead]
    groups_total: int
    groups_limit: int
    groups_offset: int
    groups_has_more: bool


class GarmentListResponse(BaseModel):
    items: list[GarmentSummaryRead]
    total: int
    limit: int
    offset: int
    has_more: bool


class PhotoGroupListResponse(BaseModel):
    items: list[PhotoGroupRead]
    total: int
    limit: int
    offset: int
    has_more: bool


class PhotoListResponse(BaseModel):
    items: list[PhotoRead]
    total: int
    limit: int
    offset: int
    has_more: bool


class AIGenerateGroupResponse(BaseModel):
    """Borrador devuelto por la IA (NO se guarda en BD hasta que el usuario pulse Guardar)."""

    title: str
    description: str
    brand: Optional[str] = None
    size: Optional[str] = None
