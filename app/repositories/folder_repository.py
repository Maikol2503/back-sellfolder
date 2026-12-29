from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.folder import Folder


class FolderRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(
        self,
        tenant_id: str,
        folder_id: str,
        include_trashed: bool = False,
    ) -> Optional[Folder]:
        stmt = (
            select(Folder)
            .options(
                joinedload(Folder.product),
                joinedload(Folder.taken_by_user),
                selectinload(Folder.photos),
            )
            .where(
                Folder.id == folder_id,
                Folder.tenant_id == tenant_id,
            )
        )
        if not include_trashed:
            stmt = stmt.where(Folder.deleted_at.is_(None))
        return self.db.scalar(stmt)

    def list_for_product(
        self,
        tenant_id: str,
        product_id: str,
        is_taken: Optional[bool] = None,
        only_trashed: bool = False,
        include_trashed: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Folder], int]:
        filters = [
            Folder.tenant_id == tenant_id,
            Folder.product_id == product_id,
        ]
        if only_trashed:
            filters.append(Folder.deleted_at.is_not(None))
        elif not include_trashed:
            filters.append(Folder.deleted_at.is_(None))

        if is_taken is not None:
            filters.append(Folder.is_taken.is_(is_taken))

        total_stmt = select(func.count()).select_from(Folder).where(*filters)
        total = int(self.db.scalar(total_stmt) or 0)

        items_stmt = (
            select(Folder)
            .options(
                joinedload(Folder.taken_by_user),
                selectinload(Folder.photos),
            )
            .where(*filters)
            .order_by(Folder.folder_number.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self.db.scalars(items_stmt).all())
        return items, total

    def next_folder_number(self, tenant_id: str, product_id: str) -> int:
        stmt = select(func.coalesce(func.max(Folder.folder_number), 0)).where(
            Folder.tenant_id == tenant_id,
            Folder.product_id == product_id,
        )
        current_max = int(self.db.scalar(stmt) or 0)
        return current_max + 1

    def create(
        self,
        tenant_id: str,
        product_id: str,
        created_by_user_id: str,
        folder_number: int,
        title: str,
        description: str,
        price: Decimal,
        label: Optional[str] = None,
    ) -> Folder:
        folder = Folder(
            tenant_id=tenant_id,
            product_id=product_id,
            created_by_user_id=created_by_user_id,
            folder_number=folder_number,
            label=label.strip() if label else None,
            title=title.strip(),
            description=description.strip(),
            price=price,
        )
        self.db.add(folder)
        self.db.flush()
        return folder

    def create_with_next_number(
        self,
        tenant_id: str,
        product_id: str,
        created_by_user_id: str,
        title: str,
        description: str,
        price: Decimal,
        label: Optional[str] = None,
        max_attempts: int = 3,
    ) -> Folder:
        """
        Asigna el siguiente folder_number disponible y protege contra colisiones concurrentes
        sobre UNIQUE(product_id, folder_number) reintentando con SAVEPOINT.
        """
        last_error: Optional[IntegrityError] = None
        for _ in range(max_attempts):
            next_num = self.next_folder_number(tenant_id, product_id)
            try:
                with self.db.begin_nested():
                    return self.create(
                        tenant_id=tenant_id,
                        product_id=product_id,
                        created_by_user_id=created_by_user_id,
                        folder_number=next_num,
                        title=title,
                        description=description,
                        price=price,
                        label=label,
                    )
            except IntegrityError as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    def atomic_take(
        self,
        tenant_id: str,
        folder_id: str,
        user_id: str,
        note: Optional[str],
        now: datetime,
    ) -> bool:
        """Actualización atómica SQL: impide que dos personas aparten la misma carpeta simultáneamente."""
        stmt = (
            update(Folder)
            .where(
                Folder.id == folder_id,
                Folder.tenant_id == tenant_id,
                Folder.deleted_at.is_(None),
                Folder.is_taken.is_(False),
            )
            .values(
                is_taken=True,
                taken_by_user_id=user_id,
                taken_at=now,
                taken_note=note.strip() if note else None,
                times_taken=Folder.times_taken + 1,
                is_published=False,
                published_at=None,
                updated_at=now,
            )
            .execution_options(synchronize_session="fetch")
        )
        result = self.db.execute(stmt)
        return bool(result.rowcount and result.rowcount == 1)
