from dataclasses import dataclass, field
from typing import Callable, Literal, Union

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.permissions import (
    ALL_PERMISSION_CODES,
    legacy_flags_to_scopes,
    resolve_permission_code,
)
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.tenant import Tenant
from app.models.tenant_member import TenantMember
from app.models.user import User
from app.repositories.rbac_repository import RbacRepository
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

PermissionScope = Literal[
    "catalog:view",
    "catalog:take",
    "catalog:create",
    "catalog:edit",
    "catalog:delete",
    "team:manage",
    "sales:view",
    "sales:create",
    "sales:manage",
    "fulfillment:view",
    "fulfillment:pack",
    "fulfillment:print_label",
]

PermissionIdentifier = Union[PermissionScope, PermissionKey]


def resolve_member_scopes(db: Session, membership: TenantMember) -> frozenset[str]:
    """
    Carga los scopes RBAC efectivos de una membresía:
    - is_owner=True concede todos los permisos del catálogo maestro.
    - En miembros normales lee `tenant_member_permissions` y solo usa los booleanos
      legacy como respaldo si la membresía aún no tiene filas en la tabla puente.
    """
    if membership.is_owner:
        return frozenset(ALL_PERMISSION_CODES)

    bridge_scopes = RbacRepository(db).get_member_permission_codes(membership.id)
    if bridge_scopes:
        return frozenset(bridge_scopes)

    return frozenset(
        legacy_flags_to_scopes(
            can_view=membership.can_view,
            can_take=membership.can_take,
            can_delete=membership.can_delete,
            can_create=membership.can_create,
            can_edit=membership.can_edit,
            can_manage_team=membership.can_manage_team,
        )
    )


@dataclass
class AuthContext:
    """Contexto verificado por petición: garantiza aislamiento multitenant (anti-IDOR) y scopes RBAC."""

    user: User
    tenant: Tenant
    membership: TenantMember
    scopes: frozenset[str] = field(default_factory=frozenset)

    def has_scope(self, permission: str) -> bool:
        if self.membership.is_owner:
            return True
        code = resolve_permission_code(permission)
        return code in self.scopes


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

    membership = TenantRepository(db).get_active_membership_with_user(
        tenant_id=tenant_id,
        user_id=user_id,
    )
    if membership is None:
        user = UserRepository(db).get_by_id(user_id)
        if user is None or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Usuario inactivo o no encontrado.",
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes acceso activo a este espacio.",
        )

    user = membership.user
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario inactivo o no encontrado.",
        )
    if membership.tenant is None or not membership.tenant.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes acceso activo a este espacio.",
        )

    scopes = resolve_member_scopes(db, membership)
    return AuthContext(
        user=user,
        tenant=membership.tenant,
        membership=membership,
        scopes=scopes,
    )


def require_owner(ctx: AuthContext = Depends(get_current_context)) -> AuthContext:
    if not ctx.membership.is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo el propietario del espacio puede realizar esta acción.",
        )
    return ctx


def require_permission(
    permission: PermissionIdentifier,
) -> Callable[[AuthContext], AuthContext]:
    """Valida que el miembro posea el scope RBAC requerido (el dueño siempre tiene todos)."""
    required_scope = resolve_permission_code(permission)

    def _checker(ctx: AuthContext = Depends(get_current_context)) -> AuthContext:
        if ctx.has_scope(required_scope):
            return ctx
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No tienes permiso ({required_scope}) en este espacio.",
        )

    return _checker


def require_any_permission(
    *permissions: PermissionIdentifier,
) -> Callable[[AuthContext], AuthContext]:
    """Valida que el miembro posea al menos uno de los scopes RBAC indicados."""
    required_scopes = tuple(resolve_permission_code(p) for p in permissions)

    def _checker(ctx: AuthContext = Depends(get_current_context)) -> AuthContext:
        if any(ctx.has_scope(scope) for scope in required_scopes):
            return ctx
        joined = ", ".join(required_scopes)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No tienes ninguno de los permisos requeridos ({joined}) en este espacio.",
        )

    return _checker
