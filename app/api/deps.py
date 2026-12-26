from dataclasses import dataclass
from typing import Callable, Literal

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.tenant import Tenant
from app.models.tenant_member import TenantMember
from app.models.user import User
from app.repositories.tenant_repository import TenantRepository
from app.repositories.user_repository import UserRepository

bearer_scheme = HTTPBearer(auto_error=False)

PermissionKey = Literal[
    "can_view",
    "can_take",
    "can_delete",
    "can_create",
    "can_edit",
    "can_manage_team",
]


@dataclass
class AuthContext:
    """Contexto verificado por petición: garantiza aislamiento multitenant (anti-IDOR)."""

    user: User
    tenant: Tenant
    membership: TenantMember


def get_current_context(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthContext:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticación requerida.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_access_token(credentials.credentials)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido o expirado.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = str(payload["sub"])
    tenant_id = str(payload["tid"])

    user = UserRepository(db).get_by_id(user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario inactivo o no encontrado.",
        )

    membership = TenantRepository(db).get_active_membership(
        tenant_id=tenant_id,
        user_id=user.id,
    )
    if membership is None or membership.tenant is None or not membership.tenant.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes acceso activo a este espacio.",
        )

    return AuthContext(
        user=user,
        tenant=membership.tenant,
        membership=membership,
    )


def require_owner(ctx: AuthContext = Depends(get_current_context)) -> AuthContext:
    if not ctx.membership.is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo el propietario del espacio puede realizar esta acción.",
        )
    return ctx


def require_permission(permission: PermissionKey) -> Callable[[AuthContext], AuthContext]:
    """Valida que el miembro tenga activado el check requerido (el dueño siempre tiene permiso)."""

    def _checker(ctx: AuthContext = Depends(get_current_context)) -> AuthContext:
        if ctx.membership.is_owner:
            return ctx
        if not bool(getattr(ctx.membership, permission, False)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"No tienes permiso ({permission}) en este espacio.",
            )
        return ctx

    return _checker
