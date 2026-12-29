from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.attribute import (
    AttributeDefinition,
    AttributeOption,
    ProductAttributeValue,
)


class AttributeRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_definitions(
        self,
        tenant_id: str,
        entity_type: Optional[str] = None,
    ) -> list[AttributeDefinition]:
        stmt = (
            select(AttributeDefinition)
            .options(selectinload(AttributeDefinition.options))
            .where(AttributeDefinition.tenant_id == tenant_id)
        )
        if entity_type:
            stmt = stmt.where(AttributeDefinition.entity_type == entity_type)
        stmt = stmt.order_by(
            AttributeDefinition.position.asc(),
            AttributeDefinition.code.asc(),
        )
        return list(self.db.scalars(stmt).all())

    def get_definition_by_id(
        self,
        tenant_id: str,
        attribute_id: str,
    ) -> Optional[AttributeDefinition]:
        stmt = (
            select(AttributeDefinition)
            .options(selectinload(AttributeDefinition.options))
            .where(
                AttributeDefinition.id == attribute_id,
                AttributeDefinition.tenant_id == tenant_id,
            )
        )
        return self.db.scalar(stmt)

    def get_definition_by_code(
        self,
        tenant_id: str,
        entity_type: str,
        code: str,
    ) -> Optional[AttributeDefinition]:
        stmt = (
            select(AttributeDefinition)
            .options(selectinload(AttributeDefinition.options))
            .where(
                AttributeDefinition.tenant_id == tenant_id,
                AttributeDefinition.entity_type == entity_type,
                AttributeDefinition.code == code.strip().lower(),
            )
        )
        return self.db.scalar(stmt)

    def create_definition(
        self,
        tenant_id: str,
        entity_type: str,
        code: str,
        label: str,
        data_type: str,
        unit: Optional[str] = None,
        is_required: bool = False,
        is_filterable: bool = True,
        position: int = 0,
    ) -> AttributeDefinition:
        defn = AttributeDefinition(
            tenant_id=tenant_id,
            entity_type=entity_type,
            code=code.strip().lower(),
            label=label.strip(),
            data_type=data_type,
            unit=unit.strip() if unit and unit.strip() else None,
            is_required=is_required,
            is_filterable=is_filterable,
            position=position,
        )
        self.db.add(defn)
        self.db.flush()
        return defn

    def get_option_by_id(
        self,
        tenant_id: str,
        attribute_id: str,
        option_id: str,
    ) -> Optional[AttributeOption]:
        stmt = select(AttributeOption).where(
            AttributeOption.id == option_id,
            AttributeOption.tenant_id == tenant_id,
            AttributeOption.attribute_id == attribute_id,
        )
        return self.db.scalar(stmt)

    def get_option_by_value(
        self,
        tenant_id: str,
        attribute_id: str,
        value: str,
    ) -> Optional[AttributeOption]:
        stmt = select(AttributeOption).where(
            AttributeOption.tenant_id == tenant_id,
            AttributeOption.attribute_id == attribute_id,
            AttributeOption.value == value.strip(),
        )
        return self.db.scalar(stmt)

    def create_option(
        self,
        tenant_id: str,
        attribute_id: str,
        value: str,
        label: str,
        position: int = 0,
        is_active: bool = True,
    ) -> AttributeOption:
        option = AttributeOption(
            tenant_id=tenant_id,
            attribute_id=attribute_id,
            value=value.strip(),
            label=label.strip(),
            position=position,
            is_active=is_active,
        )
        self.db.add(option)
        self.db.flush()
        return option

    def list_product_values(
        self,
        tenant_id: str,
        product_id: str,
    ) -> list[ProductAttributeValue]:
        stmt = (
            select(ProductAttributeValue)
            .join(
                AttributeDefinition,
                AttributeDefinition.id == ProductAttributeValue.attribute_id,
            )
            .options(
                joinedload(ProductAttributeValue.attribute),
                joinedload(ProductAttributeValue.option),
            )
            .where(
                ProductAttributeValue.tenant_id == tenant_id,
                ProductAttributeValue.product_id == product_id,
            )
            .order_by(
                AttributeDefinition.position.asc(),
                AttributeDefinition.code.asc(),
            )
        )
        return list(self.db.scalars(stmt).all())

    def get_product_value(
        self,
        tenant_id: str,
        product_id: str,
        attribute_id: str,
    ) -> Optional[ProductAttributeValue]:
        stmt = select(ProductAttributeValue).where(
            ProductAttributeValue.tenant_id == tenant_id,
            ProductAttributeValue.product_id == product_id,
            ProductAttributeValue.attribute_id == attribute_id,
        )
        return self.db.scalar(stmt)

    def upsert_product_value(
        self,
        tenant_id: str,
        product_id: str,
        attribute_id: str,
        *,
        option_id: Optional[str] = None,
        value_text: Optional[str] = None,
        value_number: Optional[Decimal] = None,
        value_bool: Optional[bool] = None,
        value_date: Optional[date] = None,
    ) -> ProductAttributeValue:
        existing = self.get_product_value(tenant_id, product_id, attribute_id)
        if existing is None:
            existing = ProductAttributeValue(
                tenant_id=tenant_id,
                product_id=product_id,
                attribute_id=attribute_id,
            )
            self.db.add(existing)

        existing.option_id = option_id
        existing.value_text = value_text
        existing.value_number = value_number
        existing.value_bool = value_bool
        existing.value_date = value_date
        self.db.flush()
        return existing
