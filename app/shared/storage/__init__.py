from app.shared.storage import backend
from app.shared.storage.backend import (
    LocalDiskStorageBackend,
    R2StorageBackend,
    StorageBackend,
    build_tenant_photo_key,
    build_tenant_sale_attachment_key,
    build_tenant_thumb_key,
    verify_key_belongs_to_tenant,
)


def __getattr__(name: str):
    if name == "storage_backend":
        return backend.storage_backend
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "LocalDiskStorageBackend",
    "R2StorageBackend",
    "StorageBackend",
    "backend",
    "build_tenant_photo_key",
    "build_tenant_sale_attachment_key",
    "build_tenant_thumb_key",
    "storage_backend",
    "verify_key_belongs_to_tenant",
]
