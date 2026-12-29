import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "EmailVerification": ("app.modules.identity.models", "EmailVerification"),
    "Permission": ("app.modules.identity.models", "Permission"),
    "RefreshToken": ("app.modules.identity.models", "RefreshToken"),
    "Tenant": ("app.modules.identity.models", "Tenant"),
    "TenantInvitation": ("app.modules.identity.models", "TenantInvitation"),
    "TenantInvitationPermission": ("app.modules.identity.models", "TenantInvitationPermission"),
    "TenantMember": ("app.modules.identity.models", "TenantMember"),
    "TenantMemberPermission": ("app.modules.identity.models", "TenantMemberPermission"),
    "TenantRole": ("app.modules.identity.models", "TenantRole"),
    "TenantRolePermission": ("app.modules.identity.models", "TenantRolePermission"),
    "TenantSettings": ("app.modules.identity.models", "TenantSettings"),
    "User": ("app.modules.identity.models", "User"),
    "AuthService": ("app.modules.identity.services", "AuthService"),
    "EmailDeliveryResult": ("app.modules.identity.services", "EmailDeliveryResult"),
    "VerifiedGoogleProfile": ("app.modules.identity.services", "VerifiedGoogleProfile"),
    "verify_google_oauth_payload": ("app.modules.identity.services", "verify_google_oauth_payload"),
    "SettingsService": ("app.modules.identity.services", "SettingsService"),
    "TeamService": ("app.modules.identity.services", "TeamService"),
    "router": ("app.modules.identity.router", "router"),
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr = _EXPORTS[name]
        return getattr(importlib.import_module(mod_name), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
