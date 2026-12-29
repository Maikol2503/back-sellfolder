from app.main import app
from app.modules import audit, catalog, fulfillment, identity, notifications, sales
from app.modules.audit import service as audit_slice_service
from app.modules.fulfillment import service as fulfillment_slice_service
from app.modules.notifications import service as notif_slice_service
from app.modules.sales import service as sales_slice_service
from app.services import (
    audit_service,
    notification_service,
    sale_service,
    shipment_service,
    storage_service,
)
from app.shared import storage as shared_storage
from app.shared.storage import backend as shared_storage_backend


def test_vertical_slices_expose_canonical_domain_apis_and_preserve_shim_identity() -> None:
    # Identidad exacta entre shims legacy y módulos canónicos (monkeypatch 100% seguro)
    assert storage_service is shared_storage_backend
    assert audit_service is audit_slice_service
    assert notification_service is notif_slice_service
    assert sale_service is sales_slice_service
    assert shipment_service is fulfillment_slice_service

    # Exports de dominio presentes en los 7 paquetes de arquitectura
    assert hasattr(shared_storage, "R2StorageBackend")
    assert hasattr(shared_storage, "build_tenant_sale_attachment_key")
    assert hasattr(identity, "AuthService")
    assert hasattr(identity, "TeamService")
    assert hasattr(identity, "SettingsService")
    assert hasattr(catalog, "CatalogService")
    assert hasattr(catalog, "PhotoService")
    assert hasattr(catalog, "AttributeService")
    assert hasattr(sales, "SaleService")
    assert hasattr(sales, "CommerceMastersService")
    assert hasattr(fulfillment, "ShipmentService")
    assert hasattr(notifications, "NotificationService")
    assert hasattr(audit, "AuditService")

    # Todos los prefijos de dominio montados en el router principal
    paths = {getattr(r, "path", "") for r in app.routes}
    for expected in (
        "/api/auth/login",
        "/api/team/members",
        "/api/settings",
        "/api/products",
        "/api/attributes",
        "/api/ai-templates",
        "/api/marketplaces",
        "/api/carriers",
        "/api/sales",
        "/api/shipments",
        "/api/notifications",
        "/api/audit",
    ):
        assert expected in paths, f"Falta ruta montada: {expected}"
