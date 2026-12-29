from datetime import datetime
from typing import Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.permissions import legacy_flags_to_scopes, scopes_to_legacy_flags
from app.models.tenant_invitation import TenantInvitation
from app.repositories.rbac_repository import RbacRepository


class InvitationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(
        self,
        tenant_id: str,
        created_by_user_id: str,
        token_hash: str,
        expires_at: Optional[datetime] = None,
        label: Optional[str] = None,
        invited_email: Optional[str] = None,
        max_uses: Optional[int] = None,
        can_view: bool = True,
        can_take: bool = True,
        can_delete: bool = False,
        can_create: bool = False,
        can_edit: bool = False,
        can_manage_team: bool = False,
        scopes: Optional[Iterable[str]] = None,
    ) -> TenantInvitation:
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

        invitation = TenantInvitation(
            tenant_id=tenant_id,
            created_by_user_id=created_by_user_id,
            token_hash=token_hash,
            expires_at=expires_at,
            label=label.strip() if label else None,
            invited_email=invited_email.strip().lower() if invited_email else None,
            max_uses=max_uses,
            can_view=can_view,
            can_take=can_take,
            can_delete=can_delete,
            can_create=can_create,
            can_edit=can_edit,
            can_manage_team=can_manage_team,
        )
        self.db.add(invitation)
        self.db.flush()

        rbac = RbacRepository(self.db)
        rbac.seed_global_permissions()
        rbac.set_invitation_permissions(invitation.id, resolved_scopes)
        return invitation

    def get_by_hash(self, token_hash: str) -> Optional[TenantInvitation]:
        stmt = (
            select(TenantInvitation)
            .options(joinedload(TenantInvitation.tenant))
            .where(TenantInvitation.token_hash == token_hash)
        )
        return self.db.scalar(stmt)

    def get_by_id_in_tenant(self, tenant_id: str, invitation_id: str) -> Optional[TenantInvitation]:
        """Filtro obligatorio por tenant_id para evitar IDOR entre tiendas."""
        stmt = select(TenantInvitation).where(
            TenantInvitation.id == invitation_id,
            TenantInvitation.tenant_id == tenant_id,
        )
        return self.db.scalar(stmt)

    def list_for_tenant(
        self,
        tenant_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[TenantInvitation], int]:
        total_stmt = (
            select(func.count())
            .select_from(TenantInvitation)
            .where(TenantInvitation.tenant_id == tenant_id)
        )
        total = int(self.db.scalar(total_stmt) or 0)

        stmt = (
            select(TenantInvitation)
            .where(TenantInvitation.tenant_id == tenant_id)
            .order_by(TenantInvitation.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(self.db.scalars(stmt).all()), total

    def list_unrevoked_for_email(self, email: str) -> list[TenantInvitation]:
        normalized = email.strip().lower()
        stmt = (
            select(TenantInvitation)
            .options(joinedload(TenantInvitation.tenant))
            .where(
                TenantInvitation.invited_email == normalized,
                TenantInvitation.revoked_at.is_(None),
            )
            .order_by(TenantInvitation.created_at.asc())
        )
        return list(self.db.scalars(stmt).all())

    def get_latest_for_email_in_tenant(
        self,
        tenant_id: str,
        email: str,
    ) -> Optional[TenantInvitation]:
        normalized = email.strip().lower()
        stmt = (
            select(TenantInvitation)
            .where(
                TenantInvitation.tenant_id == tenant_id,
                TenantInvitation.invited_email == normalized,
            )
            .order_by(TenantInvitation.created_at.desc())
            .limit(1)
        )
        return self.db.scalar(stmt)
