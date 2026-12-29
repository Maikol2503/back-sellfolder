from typing import Iterable, Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.core.permissions import DEFAULT_PERMISSIONS, DEFAULT_TENANT_ROLE_TEMPLATES
from app.models.rbac import (
    Permission,
    TenantInvitationPermission,
    TenantMemberPermission,
    TenantRole,
    TenantRolePermission,
)


class RbacRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def seed_global_permissions(self) -> dict[str, Permission]:
        """Inserta de forma idempotente el catálogo maestro global de permisos."""
        existing = {
            perm.code: perm
            for perm in self.db.scalars(select(Permission)).all()
        }
        added = False
        for seed in DEFAULT_PERMISSIONS:
            if seed.code not in existing:
                perm = Permission(
                    code=seed.code,
                    module=seed.module,
                    description=seed.description,
                )
                self.db.add(perm)
                existing[seed.code] = perm
                added = True
        if added:
            self.db.flush()
        return existing

    def list_permissions(self) -> list[Permission]:
        stmt = select(Permission).order_by(Permission.module.asc(), Permission.code.asc())
        return list(self.db.scalars(stmt).all())

    def get_permissions_by_codes(self, codes: Iterable[str]) -> dict[str, Permission]:
        normalized = sorted({c.strip() for c in codes if c and c.strip()})
        if not normalized:
            return {}
        stmt = select(Permission).where(Permission.code.in_(normalized))
        return {perm.code: perm for perm in self.db.scalars(stmt).all()}

    def seed_default_roles_for_tenant(self, tenant_id: str) -> list[TenantRole]:
        """Siembra de forma idempotente las plantillas base (Vendedor, Creador, Empaquetador) para una tienda."""
        perms_by_code = self.seed_global_permissions()
        existing_roles = {
            role.code: role
            for role in self.db.scalars(
                select(TenantRole)
                .options(selectinload(TenantRole.role_permissions))
                .where(TenantRole.tenant_id == tenant_id)
            ).all()
        }

        created_or_existing: list[TenantRole] = []
        for tpl in DEFAULT_TENANT_ROLE_TEMPLATES:
            role = existing_roles.get(tpl.code)
            if role is None:
                role = TenantRole(
                    tenant_id=tenant_id,
                    code=tpl.code,
                    name=tpl.name,
                    description=tpl.description,
                    is_system=True,
                )
                self.db.add(role)
                self.db.flush()
                existing_perm_ids: set[str] = set()
            else:
                existing_perm_ids = {rp.permission_id for rp in role.role_permissions}

            for perm_code in tpl.permission_codes:
                perm = perms_by_code.get(perm_code)
                if perm is not None and perm.id not in existing_perm_ids:
                    self.db.add(
                        TenantRolePermission(
                            role_id=role.id,
                            permission_id=perm.id,
                        )
                    )
                    existing_perm_ids.add(perm.id)
            created_or_existing.append(role)

        self.db.flush()
        return created_or_existing

    def list_roles_for_tenant(self, tenant_id: str) -> list[TenantRole]:
        stmt = (
            select(TenantRole)
            .options(
                selectinload(TenantRole.role_permissions).joinedload(
                    TenantRolePermission.permission
                )
            )
            .where(TenantRole.tenant_id == tenant_id)
            .order_by(TenantRole.is_system.desc(), TenantRole.name.asc())
        )
        return list(self.db.scalars(stmt).all())

    def get_role_by_id(self, tenant_id: str, role_id: str) -> Optional[TenantRole]:
        stmt = (
            select(TenantRole)
            .options(
                selectinload(TenantRole.role_permissions).joinedload(
                    TenantRolePermission.permission
                )
            )
            .where(
                TenantRole.id == role_id,
                TenantRole.tenant_id == tenant_id,
            )
        )
        return self.db.scalar(stmt)

    def get_member_permission_codes(self, tenant_member_id: str) -> set[str]:
        stmt = (
            select(Permission.code)
            .join(
                TenantMemberPermission,
                TenantMemberPermission.permission_id == Permission.id,
            )
            .where(TenantMemberPermission.tenant_member_id == tenant_member_id)
        )
        return set(self.db.scalars(stmt).all())

    def set_member_permissions(
        self,
        tenant_member_id: str,
        permission_codes: Iterable[str],
    ) -> set[str]:
        perms_by_code = self.get_permissions_by_codes(permission_codes)
        target_perm_ids = {p.id for p in perms_by_code.values()}

        current_rows = list(
            self.db.scalars(
                select(TenantMemberPermission).where(
                    TenantMemberPermission.tenant_member_id == tenant_member_id
                )
            ).all()
        )
        current_perm_ids = {r.permission_id for r in current_rows}

        to_remove = current_perm_ids - target_perm_ids
        if to_remove:
            self.db.execute(
                delete(TenantMemberPermission).where(
                    TenantMemberPermission.tenant_member_id == tenant_member_id,
                    TenantMemberPermission.permission_id.in_(to_remove),
                )
            )

        for perm_id in target_perm_ids - current_perm_ids:
            self.db.add(
                TenantMemberPermission(
                    tenant_member_id=tenant_member_id,
                    permission_id=perm_id,
                )
            )
        self.db.flush()
        return set(perms_by_code.keys())

    def get_invitation_permission_codes(self, tenant_invitation_id: str) -> set[str]:
        stmt = (
            select(Permission.code)
            .join(
                TenantInvitationPermission,
                TenantInvitationPermission.permission_id == Permission.id,
            )
            .where(TenantInvitationPermission.tenant_invitation_id == tenant_invitation_id)
        )
        return set(self.db.scalars(stmt).all())

    def set_invitation_permissions(
        self,
        tenant_invitation_id: str,
        permission_codes: Iterable[str],
    ) -> set[str]:
        perms_by_code = self.get_permissions_by_codes(permission_codes)
        target_perm_ids = {p.id for p in perms_by_code.values()}

        current_rows = list(
            self.db.scalars(
                select(TenantInvitationPermission).where(
                    TenantInvitationPermission.tenant_invitation_id == tenant_invitation_id
                )
            ).all()
        )
        current_perm_ids = {r.permission_id for r in current_rows}

        to_remove = current_perm_ids - target_perm_ids
        if to_remove:
            self.db.execute(
                delete(TenantInvitationPermission).where(
                    TenantInvitationPermission.tenant_invitation_id == tenant_invitation_id,
                    TenantInvitationPermission.permission_id.in_(to_remove),
                )
            )

        for perm_id in target_perm_ids - current_perm_ids:
            self.db.add(
                TenantInvitationPermission(
                    tenant_invitation_id=tenant_invitation_id,
                    permission_id=perm_id,
                )
            )
        self.db.flush()
        return set(perms_by_code.keys())
