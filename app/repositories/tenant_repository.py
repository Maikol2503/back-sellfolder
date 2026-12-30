import secrets
from typing import Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.permissions import (
    ALL_PERMISSION_CODES,
    legacy_flags_to_scopes,
    scopes_to_legacy_flags,
)
from app.core.security import slugify_text
from app.models.tenant import Tenant
from app.models.tenant_member import TenantMember
from app.repositories.rbac_repository import RbacRepository


class TenantRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(self, tenant_id: str) -> Optional[Tenant]:
        stmt = select(Tenant).where(Tenant.id == tenant_id)
        return self.db.scalar(stmt)

    def get_by_slug(self, slug: str) -> Optional[Tenant]:
        stmt = select(Tenant).where(Tenant.slug == slug)
        return self.db.scalar(stmt)

    def build_unique_slug(self, store_name: str) -> str:
        base_slug = slugify_text(store_name)
        candidate = base_slug
        while self.get_by_slug(candidate) is not None:
            candidate = f"{base_slug}-{secrets.token_hex(3)}"
        return candidate

    def create_tenant_with_owner(self, name: str, owner_id: str) -> tuple[Tenant, TenantMember]:
        slug = self.build_unique_slug(name)
        tenant = Tenant(
            name=name.strip(),
            slug=slug,
            owner_id=owner_id,
            is_active=True,
        )
        self.db.add(tenant)
        self.db.flush()

        # El dueño tiene todos los checks activados por definición
        owner_member = TenantMember(
            tenant_id=tenant.id,
            user_id=owner_id,
            is_owner=True,
            is_active=True,
            can_view=True,
            can_take=True,
            can_delete=True,
            can_create=True,
            can_edit=True,
            can_manage_team=True,
        )
        self.db.add(owner_member)
        self.db.flush()

        rbac = RbacRepository(self.db)
        rbac.seed_default_roles_for_tenant(tenant.id)
        rbac.set_member_permissions(owner_member.id, ALL_PERMISSION_CODES)
        return tenant, owner_member

    def create_member(
        self,
        tenant_id: str,
        user_id: str,
        can_view: bool = True,
        can_take: bool = True,
        can_delete: bool = False,
        can_create: bool = False,
        can_edit: bool = False,
        can_manage_team: bool = False,
        scopes: Optional[Iterable[str]] = None,
    ) -> TenantMember:
        if scopes is not None:
            resolved_scopes = set(scopes)
            flags = scopes_to_legacy_flags(resolved_scopes)
            can_view = flags["can_view"]
            can_take = flags["can_take"]
            can_delete = flags["can_delete"]
            can_create = flags["can_create"]
            can_edit = flags["can_edit"]
            can_manage_team = flags["can_manage_team"]
        else:
            resolved_scopes = legacy_flags_to_scopes(
                can_view=can_view,
                can_take=can_take,
                can_delete=can_delete,
                can_create=can_create,
                can_edit=can_edit,
                can_manage_team=can_manage_team,
            )

        member = TenantMember(
            tenant_id=tenant_id,
            user_id=user_id,
            is_owner=False,
            is_active=True,
            can_view=can_view,
            can_take=can_take,
            can_delete=can_delete,
            can_create=can_create,
            can_edit=can_edit,
            can_manage_team=can_manage_team,
        )
        self.db.add(member)
        self.db.flush()

        rbac = RbacRepository(self.db)
        rbac.seed_global_permissions()
        rbac.set_member_permissions(member.id, resolved_scopes)
        return member

    def get_active_membership(self, tenant_id: str, user_id: str) -> Optional[TenantMember]:
        stmt = (
            select(TenantMember)
            .options(joinedload(TenantMember.tenant))
            .where(
                TenantMember.tenant_id == tenant_id,
                TenantMember.user_id == user_id,
                TenantMember.is_active.is_(True),
            )
        )
        return self.db.scalar(stmt)

    def get_active_membership_with_user(
        self, tenant_id: str, user_id: str
    ) -> Optional[TenantMember]:
        """Carga membresía + usuario + espacio en una sola consulta SQL (ahorra 1 RTT por petición)."""
        stmt = (
            select(TenantMember)
            .options(
                joinedload(TenantMember.tenant),
                joinedload(TenantMember.user),
            )
            .where(
                TenantMember.tenant_id == tenant_id,
                TenantMember.user_id == user_id,
                TenantMember.is_active.is_(True),
            )
        )
        return self.db.scalar(stmt)

    def get_membership_any_status(self, tenant_id: str, user_id: str) -> Optional[TenantMember]:
        stmt = select(TenantMember).where(
            TenantMember.tenant_id == tenant_id,
            TenantMember.user_id == user_id,
        )
        return self.db.scalar(stmt)

    def get_member_by_id_in_tenant(self, tenant_id: str, member_id: str) -> Optional[TenantMember]:
        """Filtro estricto por tenant_id para impedir modificar miembros de otra tienda."""
        stmt = (
            select(TenantMember)
            .options(joinedload(TenantMember.user))
            .where(
                TenantMember.id == member_id,
                TenantMember.tenant_id == tenant_id,
            )
        )
        return self.db.scalar(stmt)

    def list_members_for_tenant(
        self,
        tenant_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[TenantMember], int]:
        total_stmt = (
            select(func.count())
            .select_from(TenantMember)
            .where(TenantMember.tenant_id == tenant_id)
        )
        total = int(self.db.scalar(total_stmt) or 0)

        stmt = (
            select(TenantMember)
            .options(joinedload(TenantMember.user))
            .where(TenantMember.tenant_id == tenant_id)
            .order_by(TenantMember.is_owner.desc(), TenantMember.created_at.asc())
            .limit(limit)
            .offset(offset)
        )
        return list(self.db.scalars(stmt).all()), total

    def list_active_memberships_for_user(self, user_id: str) -> list[TenantMember]:
        stmt = (
            select(TenantMember)
            .join(Tenant, Tenant.id == TenantMember.tenant_id)
            .options(joinedload(TenantMember.tenant))
            .where(
                TenantMember.user_id == user_id,
                TenantMember.is_active.is_(True),
                Tenant.is_active.is_(True),
            )
            .order_by(TenantMember.is_owner.desc(), TenantMember.created_at.asc())
        )
        return list(self.db.scalars(stmt).all())
