from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.schemas.auth import UserRead, _validate_password_strength

InvitationStatus = Literal["active", "used", "expired", "revoked"]


class CreateInvitationRequest(BaseModel):
    """Invitación estrictamente por correo electrónico para invitados del espacio."""

    label: Optional[str] = Field(default=None, max_length=120)
    invited_email: EmailStr
    expires_in_days: Optional[int] = Field(default=None, ge=0, le=365)
    max_uses: Optional[int] = Field(default=None, ge=0, le=500)

    # Permisos por defecto para invitados: ver/copiar/descargar y apartar/publicar/marcar vendido
    can_view: bool = True
    can_take: bool = True
    can_delete: bool = False
    can_create: bool = False
    can_edit: bool = False
    can_manage_team: bool = False
    # Scopes RBAC granulares opcionales (si se envían, tienen prioridad y sincronizan los flags legacy)
    scopes: Optional[list[str]] = None


class InvitationRead(BaseModel):
    id: str
    label: Optional[str]
    invited_email: Optional[str]
    can_view: bool
    can_take: bool
    can_delete: bool
    can_create: bool
    can_edit: bool
    can_manage_team: bool
    scopes: list[str] = Field(default_factory=list)
    max_uses: Optional[int] = None
    uses_count: int
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime]
    accepted_at: Optional[datetime]
    created_at: datetime
    status: InvitationStatus


class InvitationCreatedResponse(BaseModel):
    invitation: InvitationRead
    invite_token: str
    invite_url: str
    email_sent: bool = False
    email_delivery_note: Optional[str] = None


class InvitationListResponse(BaseModel):
    items: list[InvitationRead]
    total: int
    limit: int
    offset: int
    has_more: bool


class InvitationPreviewResponse(BaseModel):
    store_name: str
    invited_email: Optional[str]
    invited_label: Optional[str] = None
    has_existing_account: bool = False
    expires_at: Optional[datetime] = None


class AcceptInvitationRegisterRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=256)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    full_name: str = Field(..., min_length=2, max_length=120)

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        return _validate_password_strength(value)

    @field_validator("full_name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("El nombre debe tener al menos 2 caracteres válidos.")
        return cleaned


class AcceptInvitationLoginRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=256)
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class ActivateInvitedEmployeeRequest(BaseModel):
    """Permite a un invitado agregado por correo asignar su contraseña y entrar al espacio."""

    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    full_name: Optional[str] = Field(default=None, max_length=120)

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        return _validate_password_strength(value)


class TeamMemberRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user: UserRead
    is_owner: bool
    is_active: bool
    can_view: bool
    can_take: bool
    can_delete: bool
    can_create: bool
    can_edit: bool
    can_manage_team: bool
    scopes: list[str] = Field(default_factory=list)
    created_at: datetime


class TeamMemberListResponse(BaseModel):
    items: list[TeamMemberRead]
    total: int
    limit: int
    offset: int
    has_more: bool


class UpdateMemberPermissionsRequest(BaseModel):
    is_active: Optional[bool] = None
    can_view: Optional[bool] = None
    can_take: Optional[bool] = None
    can_delete: Optional[bool] = None
    can_create: Optional[bool] = None
    can_edit: Optional[bool] = None
    can_manage_team: Optional[bool] = None
    scopes: Optional[list[str]] = None


class UpdateInvitationPermissionsRequest(BaseModel):
    label: Optional[str] = Field(default=None, max_length=120)
    can_view: Optional[bool] = None
    can_take: Optional[bool] = None
    can_delete: Optional[bool] = None
    can_create: Optional[bool] = None
    can_edit: Optional[bool] = None
    can_manage_team: Optional[bool] = None
    scopes: Optional[list[str]] = None


class PermissionCatalogItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    module: str
    description: str


class TenantRoleRead(BaseModel):
    id: str
    code: str
    name: str
    description: Optional[str] = None
    is_system: bool
    scopes: list[str] = Field(default_factory=list)


class TeamRbacMetaResponse(BaseModel):
    permissions: list[PermissionCatalogItemRead]
    roles: list[TenantRoleRead]
