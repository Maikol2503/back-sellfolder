from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.attribute import ProductAttributeValueRead

ProductStatus = Literal["available", "sold", "archived"]


class CreateProductRequest(BaseModel):
    """Permite subir primero solo las fotos (código opcional y textos opcionales para IA)."""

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


class UpdateProductRequest(BaseModel):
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
    status: Optional[ProductStatus] = None


class UpdateProductStatusRequest(BaseModel):
    status: ProductStatus


class CreateFolderRequest(BaseModel):
    """Título, descripción y precio son opcionales al crear la carpeta."""

    label: Optional[str] = Field(default=None, max_length=100)
    title: Optional[str] = Field(default="", max_length=180)
    description: Optional[str] = Field(default="", max_length=5000)
    price: Optional[Decimal] = Field(
        default=Decimal("0.00"),
        ge=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
    )


class UpdateFolderRequest(BaseModel):
    label: Optional[str] = Field(default=None, max_length=100)
    title: Optional[str] = Field(default=None, max_length=180)
    description: Optional[str] = Field(default=None, max_length=5000)
    price: Optional[Decimal] = Field(
        default=None,
        ge=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
    )


class TakeFolderRequest(BaseModel):
    note: Optional[str] = Field(default=None, max_length=200)


class PublishFolderRequest(BaseModel):
    is_published: bool


class ReorderPhotosRequest(BaseModel):
    photo_ids: list[str] = Field(..., min_length=1, max_length=60)


class BulkPhotosActionRequest(BaseModel):
    photo_ids: list[str] = Field(..., min_length=1, max_length=200)


class BulkPhotosActionResponse(BaseModel):
    processed_count: int


class MovePhotosRequest(BaseModel):
    product_id: str = Field(..., min_length=10, max_length=36)
    photo_ids: list[str] = Field(..., min_length=1, max_length=60)
    target_folder_id: Optional[str] = Field(default=None, max_length=36)


class PhotoRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    product_id: str
    folder_id: Optional[str] = None
    product_code: Optional[str] = None
    folder_number: Optional[int] = None
    original_filename: str
    mime_type: str
    file_size_bytes: int
    width: int
    height: int
    position: int
    deleted_at: Optional[datetime]
    created_at: datetime


class PhotoSignedUrlResponse(BaseModel):
    photo_id: str
    variant: Literal["thumb", "full"]
    delivery: Literal["presigned", "proxy"]
    url: Optional[str] = None
    expires_in: int
    expires_at: datetime
    mime_type: str


class TakenByUserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    full_name: str
    email: str


class FolderRead(BaseModel):
    id: str
    product_id: str
    folder_number: int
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


class ProductSummaryRead(BaseModel):
    id: str
    code: Optional[str] = None
    name: Optional[str] = None
    size: Optional[str]
    brand: Optional[str]
    base_price: Optional[Decimal]
    status: ProductStatus
    total_folders_count: int
    available_folders_count: int
    loose_photos_count: int = 0
    cover_photo_id: Optional[str] = None
    taken_by_names: list[str] = []
    deleted_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime


class ProductDetailRead(ProductSummaryRead):
    description: Optional[str] = None
    notes: Optional[str]
    loose_photos: list[PhotoRead] = []
    attributes: list[ProductAttributeValueRead] = []
    folders: list[FolderRead]
    folders_total: int
    folders_limit: int
    folders_offset: int
    folders_has_more: bool


class ProductListResponse(BaseModel):
    items: list[ProductSummaryRead]
    total: int
    limit: int
    offset: int
    has_more: bool
    next_cursor: Optional[str] = None


class FolderListResponse(BaseModel):
    items: list[FolderRead]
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


class AIGenerateFolderRequest(BaseModel):
    """Indicaciones opcionales y plantilla de IA elegida para una generación puntual."""

    extra_instructions: Optional[str] = Field(default=None, max_length=1500)
    template_id: Optional[str] = Field(default=None, max_length=36)


class AIGenerateFolderResponse(BaseModel):
    """Borrador devuelto por la IA (NO se guarda en BD hasta que el usuario pulse Guardar)."""

    title: str
    description: str
    brand: Optional[str] = None
    size: Optional[str] = None
