from decimal import Decimal
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.models.attribute import AttributeDefinition, ProductAttributeValue
from app.repositories.attribute_repository import AttributeRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.product_repository import ProductRepository
from app.schemas.attribute import (
    AttributeDefinitionCreate,
    AttributeDefinitionListResponse,
    AttributeDefinitionRead,
    AttributeDefinitionUpdate,
    AttributeOptionCreate,
    AttributeOptionRead,
    AttributeOptionUpdate,
    ProductAttributesBulkUpdateRequest,
    ProductAttributeValueRead,
)


def _format_number(value: Decimal) -> str:
    normalized = value.normalize()
    text_val = format(normalized, "f")
    if "." in text_val:
        text_val = text_val.rstrip("0").rstrip(".")
    return text_val


def to_product_attribute_value_read(row: ProductAttributeValue) -> ProductAttributeValueRead:
    attr = row.attribute
    opt = row.option
    display: Optional[str] = None
    if attr.data_type == "select":
        display = opt.label if opt is not None else None
    elif attr.data_type == "number" and row.value_number is not None:
        num_str = _format_number(row.value_number)
        display = f"{num_str} {attr.unit}" if attr.unit else num_str
    elif attr.data_type == "boolean" and row.value_bool is not None:
        display = "Sí" if row.value_bool else "No"
    elif attr.data_type == "date" and row.value_date is not None:
        display = row.value_date.isoformat()
    elif attr.data_type == "text" and row.value_text is not None:
        display = f"{row.value_text} {attr.unit}" if attr.unit else row.value_text

    return ProductAttributeValueRead(
        id=row.id,
        attribute_id=row.attribute_id,
        attribute_code=attr.code,
        attribute_label=attr.label,
        data_type=attr.data_type,  # type: ignore[arg-type]
        unit=attr.unit,
        option_id=row.option_id,
        option_value=opt.value if opt is not None else None,
        option_label=opt.label if opt is not None else None,
        value_text=row.value_text,
        value_number=row.value_number,
        value_bool=row.value_bool,
        value_date=row.value_date,
        display_value=display,
    )


class AttributeService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = AttributeRepository(db)
        self.products = ProductRepository(db)
        self.audit = AuditRepository(db)

    def list_definitions(
        self,
        ctx: AuthContext,
        entity_type: Optional[str] = None,
    ) -> AttributeDefinitionListResponse:
        rows = self.repo.list_definitions(ctx.tenant.id, entity_type=entity_type)
        return AttributeDefinitionListResponse(
            items=[AttributeDefinitionRead.model_validate(r) for r in rows],
            total=len(rows),
        )

    def create_definition(
        self,
        ctx: AuthContext,
        payload: AttributeDefinitionCreate,
        ip_address: Optional[str] = None,
    ) -> AttributeDefinitionRead:
        existing = self.repo.get_definition_by_code(
            ctx.tenant.id,
            payload.entity_type,
            payload.code,
        )
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ya existe un atributo con código '{payload.code}' para '{payload.entity_type}'.",
            )

        if payload.options and payload.data_type != "select":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Solo los atributos de tipo 'select' admiten opciones predefinidas.",
            )

        try:
            defn = self.repo.create_definition(
                tenant_id=ctx.tenant.id,
                entity_type=payload.entity_type,
                code=payload.code,
                label=payload.label,
                data_type=payload.data_type,
                unit=payload.unit,
                is_required=payload.is_required,
                is_filterable=payload.is_filterable,
                position=payload.position,
            )
            seen_values: set[str] = set()
            for idx, opt in enumerate(payload.options):
                if opt.value in seen_values:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Opción duplicada '{opt.value}' en el atributo '{payload.code}'.",
                    )
                seen_values.add(opt.value)
                self.repo.create_option(
                    tenant_id=ctx.tenant.id,
                    attribute_id=defn.id,
                    value=opt.value,
                    label=opt.label,
                    position=opt.position if opt.position else idx,
                    is_active=opt.is_active,
                )

            self.audit.log(
                action="ATTRIBUTE_DEFINITION_CREATED",
                tenant_id=ctx.tenant.id,
                user_id=ctx.user.id,
                entity_type="attribute_definition",
                entity_id=defn.id,
                details={
                    "entity_type": defn.entity_type,
                    "code": defn.code,
                    "data_type": defn.data_type,
                },
                ip_address=ip_address,
            )
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Conflicto de unicidad al crear el atributo dinámico.",
            ) from exc

        loaded = self.repo.get_definition_by_id(ctx.tenant.id, defn.id)
        return AttributeDefinitionRead.model_validate(loaded or defn)

    def update_definition(
        self,
        ctx: AuthContext,
        attribute_id: str,
        payload: AttributeDefinitionUpdate,
        ip_address: Optional[str] = None,
    ) -> AttributeDefinitionRead:
        defn = self.repo.get_definition_by_id(ctx.tenant.id, attribute_id)
        if defn is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Atributo no encontrado en este espacio.",
            )

        fields_set = payload.model_fields_set
        if "label" in fields_set and payload.label is not None:
            defn.label = payload.label.strip()
        if "unit" in fields_set:
            defn.unit = payload.unit.strip() if payload.unit and payload.unit.strip() else None
        if "is_required" in fields_set and payload.is_required is not None:
            defn.is_required = payload.is_required
        if "is_filterable" in fields_set and payload.is_filterable is not None:
            defn.is_filterable = payload.is_filterable
        if "position" in fields_set and payload.position is not None:
            defn.position = payload.position

        self.audit.log(
            action="ATTRIBUTE_DEFINITION_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="attribute_definition",
            entity_id=defn.id,
            details={"code": defn.code, "label": defn.label},
            ip_address=ip_address,
        )
        self.db.commit()
        loaded = self.repo.get_definition_by_id(ctx.tenant.id, defn.id)
        return AttributeDefinitionRead.model_validate(loaded or defn)

    def delete_definition(
        self,
        ctx: AuthContext,
        attribute_id: str,
        ip_address: Optional[str] = None,
    ) -> None:
        defn = self.repo.get_definition_by_id(ctx.tenant.id, attribute_id)
        if defn is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Atributo no encontrado en este espacio.",
            )
        code = defn.code
        self.db.delete(defn)
        self.audit.log(
            action="ATTRIBUTE_DEFINITION_DELETED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="attribute_definition",
            entity_id=attribute_id,
            details={"code": code},
            ip_address=ip_address,
        )
        self.db.commit()

    def add_option(
        self,
        ctx: AuthContext,
        attribute_id: str,
        payload: AttributeOptionCreate,
    ) -> AttributeOptionRead:
        defn = self.repo.get_definition_by_id(ctx.tenant.id, attribute_id)
        if defn is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Atributo no encontrado en este espacio.",
            )
        if defn.data_type != "select":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Solo se pueden añadir opciones a atributos de tipo 'select'.",
            )
        clash = self.repo.get_option_by_value(ctx.tenant.id, defn.id, payload.value)
        if clash is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"La opción '{payload.value}' ya existe en este atributo.",
            )
        opt = self.repo.create_option(
            tenant_id=ctx.tenant.id,
            attribute_id=defn.id,
            value=payload.value,
            label=payload.label,
            position=payload.position,
            is_active=payload.is_active,
        )
        self.db.commit()
        return AttributeOptionRead.model_validate(opt)

    def update_option(
        self,
        ctx: AuthContext,
        attribute_id: str,
        option_id: str,
        payload: AttributeOptionUpdate,
    ) -> AttributeOptionRead:
        opt = self.repo.get_option_by_id(ctx.tenant.id, attribute_id, option_id)
        if opt is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Opción de atributo no encontrada en este espacio.",
            )
        fields_set = payload.model_fields_set
        if "label" in fields_set and payload.label is not None:
            opt.label = payload.label.strip()
        if "position" in fields_set and payload.position is not None:
            opt.position = payload.position
        if "is_active" in fields_set and payload.is_active is not None:
            opt.is_active = payload.is_active
        self.db.commit()
        return AttributeOptionRead.model_validate(opt)

    def delete_option(
        self,
        ctx: AuthContext,
        attribute_id: str,
        option_id: str,
    ) -> None:
        opt = self.repo.get_option_by_id(ctx.tenant.id, attribute_id, option_id)
        if opt is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Opción de atributo no encontrada en este espacio.",
            )
        self.db.delete(opt)
        self.db.commit()

    def list_product_values(
        self,
        ctx: AuthContext,
        product_id: str,
    ) -> list[ProductAttributeValueRead]:
        product = self.products.get_by_id(ctx.tenant.id, product_id, include_trashed=True)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )
        rows = self.repo.list_product_values(ctx.tenant.id, product.id)
        return [to_product_attribute_value_read(r) for r in rows]

    def _resolve_product_attribute_def(
        self,
        tenant_id: str,
        attribute_id: Optional[str],
        attribute_code: Optional[str],
    ) -> AttributeDefinition:
        defn: Optional[AttributeDefinition] = None
        if attribute_id:
            defn = self.repo.get_definition_by_id(tenant_id, attribute_id)
        elif attribute_code:
            defn = self.repo.get_definition_by_code(tenant_id, "product", attribute_code)
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cada valor debe indicar 'attribute_id' o 'attribute_code'.",
            )
        if defn is None or defn.entity_type != "product":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Atributo de producto no encontrado en este espacio.",
            )
        return defn

    def set_product_values(
        self,
        ctx: AuthContext,
        product_id: str,
        payload: ProductAttributesBulkUpdateRequest,
        ip_address: Optional[str] = None,
    ) -> list[ProductAttributeValueRead]:
        product = self.products.get_by_id(ctx.tenant.id, product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado en este espacio.",
            )

        for item in payload.values:
            defn = self._resolve_product_attribute_def(
                ctx.tenant.id,
                item.attribute_id,
                item.attribute_code,
            )

            # Borrar valor si todos los campos vienen vacíos/None
            if (
                item.option_id is None
                and item.option_value is None
                and item.value_text is None
                and item.value_number is None
                and item.value_bool is None
                and item.value_date is None
            ):
                existing = self.repo.get_product_value(ctx.tenant.id, product.id, defn.id)
                if existing is not None:
                    self.db.delete(existing)
                    self.db.flush()
                continue

            if defn.data_type == "select":
                option = None
                if item.option_id:
                    option = self.repo.get_option_by_id(ctx.tenant.id, defn.id, item.option_id)
                elif item.option_value:
                    option = self.repo.get_option_by_value(
                        ctx.tenant.id,
                        defn.id,
                        item.option_value,
                    )
                if option is None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Opción inválida para el atributo '{defn.code}'.",
                    )
                self.repo.upsert_product_value(
                    ctx.tenant.id,
                    product.id,
                    defn.id,
                    option_id=option.id,
                )
            elif defn.data_type == "number":
                if item.value_number is None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"El atributo numérico '{defn.code}' requiere 'value_number'.",
                    )
                self.repo.upsert_product_value(
                    ctx.tenant.id,
                    product.id,
                    defn.id,
                    value_number=item.value_number,
                )
            elif defn.data_type == "boolean":
                if item.value_bool is None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"El atributo booleano '{defn.code}' requiere 'value_bool'.",
                    )
                self.repo.upsert_product_value(
                    ctx.tenant.id,
                    product.id,
                    defn.id,
                    value_bool=item.value_bool,
                )
            elif defn.data_type == "date":
                if item.value_date is None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"El atributo de fecha '{defn.code}' requiere 'value_date'.",
                    )
                self.repo.upsert_product_value(
                    ctx.tenant.id,
                    product.id,
                    defn.id,
                    value_date=item.value_date,
                )
            else:  # 'text'
                cleaned_text = (item.value_text or "").strip()
                if not cleaned_text:
                    existing = self.repo.get_product_value(ctx.tenant.id, product.id, defn.id)
                    if existing is not None:
                        self.db.delete(existing)
                        self.db.flush()
                    continue
                self.repo.upsert_product_value(
                    ctx.tenant.id,
                    product.id,
                    defn.id,
                    value_text=cleaned_text,
                )

        self.audit.log(
            action="PRODUCT_ATTRIBUTES_UPDATED",
            tenant_id=ctx.tenant.id,
            user_id=ctx.user.id,
            entity_type="product",
            entity_id=product.id,
            details={"code": product.code, "attributes_count": len(payload.values)},
            ip_address=ip_address,
        )
        self.db.commit()
        rows = self.repo.list_product_values(ctx.tenant.id, product.id)
        return [to_product_attribute_value_read(r) for r in rows]
