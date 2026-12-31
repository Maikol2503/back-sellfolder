from datetime import datetime
import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


def _validate_password_strength(value: str) -> str:
    if len(value) < 8:
        raise ValueError("La contraseña debe tener al menos 8 caracteres.")
    if len(value) > 128:
        raise ValueError("La contraseña no puede superar los 128 caracteres.")
    if not re.search(r"[A-Z]", value):
        raise ValueError("La contraseña debe incluir al menos una letra mayúscula.")
    if not re.search(r"\d", value):
        raise ValueError("La contraseña debe incluir al menos un número.")
    return value


class EmailLookupRequest(BaseModel):
    email: EmailStr


class EmailLookupResponse(BaseModel):
    email: str
    next_step: Literal["login", "invited", "register"]
    invited_store_names: list[str] = Field(default_factory=list)
    suggested_name: Optional[str] = None


class RegisterOwnerRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    full_name: str = Field(..., min_length=2, max_length=120)
    store_name: str = Field(..., min_length=2, max_length=120)

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        return _validate_password_strength(value)

    @field_validator("full_name", "store_name")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("El campo debe tener al menos 2 caracteres válidos.")
        return cleaned


class RegisterStartRequest(BaseModel):
    first_name: str = Field(..., min_length=2, max_length=60)
    last_name: str = Field(..., min_length=2, max_length=60)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        return _validate_password_strength(value)

    @field_validator("first_name", "last_name")
    @classmethod
    def strip_names(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("El nombre y apellido deben tener al menos 2 caracteres.")
        return cleaned


class RegisterStartResponse(BaseModel):
    status: Literal["code_sent", "needs_workspace"]
    email: str
    full_name: str
    expires_in_seconds: int = 600
    setup_token: Optional[str] = None
    suggested_store_name: Optional[str] = None


class RegisterVerifyCodeRequest(BaseModel):
    email: EmailStr
    code: str = Field(..., min_length=4, max_length=12)

    @field_validator("code")
    @classmethod
    def normalize_code(cls, value: str) -> str:
        digits = re.sub(r"\s+", "", value)
        if not re.fullmatch(r"\d{6}", digits):
            raise ValueError("El código debe tener 6 dígitos numéricos.")
        return digits


class RegisterVerifyCodeResponse(BaseModel):
    setup_token: str
    email: str
    full_name: str
    suggested_store_name: Optional[str] = None


class RegisterResumeStatusRequest(BaseModel):
    setup_token: str = Field(..., min_length=20, max_length=256)


class RegisterResumeStatusResponse(BaseModel):
    valid: bool
    email: Optional[str] = None
    full_name: Optional[str] = None
    suggested_store_name: Optional[str] = None


class RegisterCompleteWorkspaceRequest(BaseModel):
    setup_token: str = Field(..., min_length=20, max_length=256)
    store_name: str = Field(..., min_length=2, max_length=120)

    @field_validator("store_name")
    @classmethod
    def strip_workspace_name(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("El nombre del espacio debe tener al menos 2 caracteres.")
        return cleaned


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)
    tenant_id: Optional[str] = None


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(..., min_length=20, max_length=256)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(..., min_length=20, max_length=256)


class SwitchTenantRequest(BaseModel):
    tenant_id: str = Field(..., min_length=10, max_length=36)


class CreateStoreRequest(BaseModel):
    store_name: str = Field(..., min_length=2, max_length=120)

    @field_validator("store_name")
    @classmethod
    def strip_store_name(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("El nombre del espacio debe tener al menos 2 caracteres.")
        return cleaned


class PermissionsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    is_owner: bool
    can_view: bool
    can_take: bool
    can_delete: bool
    can_create: bool
    can_edit: bool
    can_manage_team: bool
    scopes: list[str] = Field(default_factory=list)


class TenantRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    slug: str


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    full_name: str
    created_at: datetime


class MembershipSummaryRead(BaseModel):
    tenant: TenantRead
    permissions: PermissionsRead


class TokenPairRead(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class AuthResponse(BaseModel):
    tokens: TokenPairRead
    user: UserRead
    active_tenant: TenantRead
    permissions: PermissionsRead
    available_stores: list[MembershipSummaryRead] = Field(default_factory=list)


class MeResponse(BaseModel):
    user: UserRead
    active_tenant: TenantRead
    permissions: PermissionsRead
    available_stores: list[MembershipSummaryRead]


class UpdateProfileRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, v: str) -> str:
        cleaned = " ".join(v.strip().split())
        if len(cleaned) < 2:
            raise ValueError("El nombre de usuario debe tener al menos 2 caracteres.")
        return cleaned


class GoogleOAuthConfigResponse(BaseModel):
    enabled: bool
    client_id: Optional[str] = None


class GoogleAuthRequest(BaseModel):
    access_token: Optional[str] = Field(default=None, min_length=10, max_length=4096)
    id_token: Optional[str] = Field(default=None, min_length=10, max_length=4096)
    store_name: Optional[str] = Field(default=None, max_length=120)
    invite_token: Optional[str] = Field(default=None, max_length=256)


class GoogleAuthResponse(BaseModel):
    status: Literal["authenticated", "needs_workspace"]
    auth: Optional[AuthResponse] = None
    google_email: Optional[str] = None
    google_name: Optional[str] = None
    suggested_store_name: Optional[str] = None
