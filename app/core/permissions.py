from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class PermissionSeed:
    code: str
    module: str
    description: str


@dataclass(frozen=True)
class RoleTemplateSeed:
    code: str
    name: str
    description: str
    permission_codes: tuple[str, ...]


DEFAULT_PERMISSIONS: tuple[PermissionSeed, ...] = (
    # Catálogo
    PermissionSeed(
        code="catalog:view",
        module="catalog",
        description="Ver catálogo, productos, carpetas y fotografías",
    ),
    PermissionSeed(
        code="catalog:take",
        module="catalog",
        description="Apartar, liberar, publicar carpetas y marcar productos vendidos",
    ),
    PermissionSeed(
        code="catalog:create",
        module="catalog",
        description="Crear productos, carpetas y subir fotografías",
    ),
    PermissionSeed(
        code="catalog:edit",
        module="catalog",
        description="Editar productos, carpetas y reordenar o mover fotografías",
    ),
    PermissionSeed(
        code="catalog:delete",
        module="catalog",
        description="Enviar productos, carpetas y fotografías a la papelera",
    ),
    # Equipo
    PermissionSeed(
        code="team:manage",
        module="team",
        description="Gestionar invitaciones, roles y permisos del equipo",
    ),
    # Ventas
    PermissionSeed(
        code="sales:view",
        module="sales",
        description="Ver listado y detalle de ventas de la tienda",
    ),
    PermissionSeed(
        code="sales:create",
        module="sales",
        description="Registrar nuevas ventas internas o externas",
    ),
    PermissionSeed(
        code="sales:manage",
        module="sales",
        description="Editar, cancelar y administrar ventas y adjuntos",
    ),
    # Empaquetado y envíos
    PermissionSeed(
        code="fulfillment:view",
        module="fulfillment",
        description="Ver cola de empaquetado y estado de envíos",
    ),
    PermissionSeed(
        code="fulfillment:pack",
        module="fulfillment",
        description="Marcar pedidos como empaquetados o enviados y añadir notas",
    ),
    PermissionSeed(
        code="fulfillment:print_label",
        module="fulfillment",
        description="Acceder e imprimir etiquetas de envío privadas",
    ),
)

ALL_PERMISSION_CODES: tuple[str, ...] = tuple(p.code for p in DEFAULT_PERMISSIONS)
ALL_PERMISSION_CODE_SET: frozenset[str] = frozenset(ALL_PERMISSION_CODES)

DEFAULT_TENANT_ROLE_TEMPLATES: tuple[RoleTemplateSeed, ...] = (
    RoleTemplateSeed(
        code="seller",
        name="Vendedor",
        description="Consulta el catálogo, aparta/publica carpetas y registra ventas.",
        permission_codes=(
            "catalog:view",
            "catalog:take",
            "sales:view",
            "sales:create",
        ),
    ),
    RoleTemplateSeed(
        code="creator",
        name="Creador",
        description="Gestiona productos, carpetas y fotografías del catálogo.",
        permission_codes=(
            "catalog:view",
            "catalog:take",
            "catalog:create",
            "catalog:edit",
            "catalog:delete",
        ),
    ),
    RoleTemplateSeed(
        code="packer",
        name="Empaquetador",
        description="Gestiona la cola de empaquetado, etiquetas privadas y envíos.",
        permission_codes=(
            "fulfillment:view",
            "fulfillment:pack",
            "fulfillment:print_label",
        ),
    ),
)

LEGACY_FLAG_TO_PERMISSION_CODE: dict[str, str] = {
    "can_view": "catalog:view",
    "can_take": "catalog:take",
    "can_create": "catalog:create",
    "can_edit": "catalog:edit",
    "can_delete": "catalog:delete",
    "can_manage_team": "team:manage",
}

PERMISSION_CODE_TO_LEGACY_FLAG: dict[str, str] = {
    code: flag for flag, code in LEGACY_FLAG_TO_PERMISSION_CODE.items()
}

# Dependencias de lectura dentro de cada módulo
MODULE_VIEW_REQUIREMENTS: dict[str, str] = {
    "catalog:take": "catalog:view",
    "catalog:create": "catalog:view",
    "catalog:edit": "catalog:view",
    "catalog:delete": "catalog:view",
    "sales:create": "sales:view",
    "sales:manage": "sales:view",
    "fulfillment:pack": "fulfillment:view",
    "fulfillment:print_label": "fulfillment:view",
}


def resolve_permission_code(permission: str) -> str:
    """Normaliza un permiso legacy ('can_edit') o scope ('catalog:edit') al código de scope."""
    return LEGACY_FLAG_TO_PERMISSION_CODE.get(permission, permission)


def legacy_flags_to_scopes(
    *,
    can_view: bool = False,
    can_take: bool = False,
    can_delete: bool = False,
    can_create: bool = False,
    can_edit: bool = False,
    can_manage_team: bool = False,
) -> set[str]:
    flags = {
        "can_view": can_view,
        "can_take": can_take,
        "can_delete": can_delete,
        "can_create": can_create,
        "can_edit": can_edit,
        "can_manage_team": can_manage_team,
    }
    return {
        LEGACY_FLAG_TO_PERMISSION_CODE[flag]
        for flag, enabled in flags.items()
        if enabled
    }


def scopes_to_legacy_flags(scopes: Iterable[str]) -> dict[str, bool]:
    scope_set = set(scopes)
    return {
        flag: (code in scope_set)
        for flag, code in LEGACY_FLAG_TO_PERMISSION_CODE.items()
    }


def ordered_scopes(scopes: Iterable[str]) -> list[str]:
    scope_set = set(scopes)
    ordered = [code for code in ALL_PERMISSION_CODES if code in scope_set]
    extras = sorted(scope_set - ALL_PERMISSION_CODE_SET)
    return ordered + extras
