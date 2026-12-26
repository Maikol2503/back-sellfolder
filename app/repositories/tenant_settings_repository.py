import json
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tenant_settings import TenantSettings


class TenantSettingsRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_tenant_id(self, tenant_id: str) -> Optional[TenantSettings]:
        stmt = select(TenantSettings).where(TenantSettings.tenant_id == tenant_id)
        return self.db.scalar(stmt)

    def get_or_create(self, tenant_id: str) -> TenantSettings:
        existing = self.get_by_tenant_id(tenant_id)
        if existing is not None:
            return existing

        created = TenantSettings(
            tenant_id=tenant_id,
            image_optimization_enabled=True,
            image_max_dimension_px=1080,
            image_quality=76,
            image_output_format="jpeg",
            extra_settings=json.dumps({}, ensure_ascii=False),
        )
        self.db.add(created)
        self.db.flush()
        return created

    @staticmethod
    def parse_extra_settings(raw: Optional[str]) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}
