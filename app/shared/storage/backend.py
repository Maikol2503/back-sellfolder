from pathlib import Path
import re
from typing import Optional, Protocol

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from app.core.config import settings

_SAFE_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def build_tenant_photo_key(
    tenant_id: str,
    product_id: str,
    folder_id: Optional[str],
    file_uuid: str,
    extension: str,
) -> str:
    """
    Construye la ruta aislada por espacio de trabajo (multitenant):
    - Foto en carpeta: tenants/<tenant_id>/products/<product_id>/folders/<folder_id>/<uuid>.<ext>
    - Foto suelta:     tenants/<tenant_id>/products/<product_id>/loose/<uuid>.<ext>
    """
    folder_segment = folder_id if folder_id else "loose"
    for label, segment in [
        ("tenant_id", tenant_id),
        ("product_id", product_id),
        ("folder_segment", folder_segment),
        ("file_uuid", file_uuid),
        ("extension", extension),
    ]:
        if not segment or not _SAFE_SEGMENT_RE.match(segment):
            raise ValueError(f"Segmento inválido en ruta de almacenamiento: {label}")

    if folder_id:
        return f"tenants/{tenant_id}/products/{product_id}/folders/{folder_id}/{file_uuid}.{extension}"
    return f"tenants/{tenant_id}/products/{product_id}/loose/{file_uuid}.{extension}"


def build_tenant_thumb_key(
    tenant_id: str,
    product_id: str,
    folder_id: Optional[str],
    file_uuid: str,
    extension: str = "webp",
) -> str:
    """
    Construye la ruta aislada por tienda para la variante miniatura WebP (máx. 400px):
    - Foto en carpeta: tenants/<tenant_id>/products/<product_id>/folders/<folder_id>/thumbs/<uuid>.webp
    - Foto suelta:     tenants/<tenant_id>/products/<product_id>/loose/thumbs/<uuid>.webp
    """
    folder_segment = folder_id if folder_id else "loose"
    for label, segment in [
        ("tenant_id", tenant_id),
        ("product_id", product_id),
        ("folder_segment", folder_segment),
        ("file_uuid", file_uuid),
        ("extension", extension),
    ]:
        if not segment or not _SAFE_SEGMENT_RE.match(segment):
            raise ValueError(f"Segmento inválido en ruta de miniatura: {label}")

    if folder_id:
        return f"tenants/{tenant_id}/products/{product_id}/folders/{folder_id}/thumbs/{file_uuid}.{extension}"
    return f"tenants/{tenant_id}/products/{product_id}/loose/thumbs/{file_uuid}.{extension}"


def build_tenant_sale_attachment_key(
    tenant_id: str,
    sale_id: str,
    file_uuid: str,
    extension: str,
) -> str:
    """
    Construye la ruta privada aislada por tienda para adjuntos de venta en R2/disco:
    tenants/<tenant_id>/sales/<sale_id>/<uuid>.<ext>
    """
    for label, segment in [
        ("tenant_id", tenant_id),
        ("sale_id", sale_id),
        ("file_uuid", file_uuid),
        ("extension", extension),
    ]:
        if not segment or not _SAFE_SEGMENT_RE.match(segment):
            raise ValueError(f"Segmento inválido en ruta de adjunto de venta: {label}")

    return f"tenants/{tenant_id}/sales/{sale_id}/{file_uuid}.{extension}"


def verify_key_belongs_to_tenant(storage_key: str, tenant_id: str) -> None:
    """Defensa en profundidad: impide que una tienda lea o borre archivos de otra carpeta en R2/disco."""
    expected_prefix = f"tenants/{tenant_id}/"
    legacy_prefix = f"{tenant_id}/"
    if not (storage_key.startswith(expected_prefix) or storage_key.startswith(legacy_prefix)):
        raise PermissionError("Acceso bloqueado: el archivo no pertenece a la carpeta de este espacio.")


def _validate_object_key(storage_key: str) -> str:
    if (
        not storage_key
        or storage_key.startswith("/")
        or "\\" in storage_key
        or ".." in storage_key.split("/")
    ):
        raise ValueError("Clave de almacenamiento inválida o intento de Path Traversal bloqueado.")
    return storage_key


class StorageBackend(Protocol):
    """Interfaz desacoplada para disco local o Cloudflare R2 (compatible con S3)."""

    def save_bytes(
        self,
        storage_key: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> None: ...

    def read_bytes(self, storage_key: str) -> bytes: ...

    def delete_file(self, storage_key: str) -> None: ...

    def resolve_local_path(self, storage_key: str) -> Optional[Path]: ...

    def generate_presigned_get_url(
        self,
        storage_key: str,
        *,
        expires_in_seconds: int = 360,
        response_content_type: Optional[str] = None,
        response_content_disposition: Optional[str] = None,
    ) -> Optional[str]: ...


class LocalDiskStorageBackend:
    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self.base_dir = (base_dir or settings.upload_path).resolve()

    def _safe_path(self, storage_key: str) -> Path:
        _validate_object_key(storage_key)
        candidate = (self.base_dir / storage_key).resolve()
        try:
            candidate.relative_to(self.base_dir)
        except ValueError as exc:
            raise ValueError("Intento de Path Traversal bloqueado.") from exc
        return candidate

    def save_bytes(
        self,
        storage_key: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        target = self._safe_path(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def read_bytes(self, storage_key: str) -> bytes:
        target = self._safe_path(storage_key)
        if not target.is_file():
            raise FileNotFoundError(storage_key)
        return target.read_bytes()

    def delete_file(self, storage_key: str) -> None:
        target = self._safe_path(storage_key)
        if target.is_file():
            target.unlink()

    def resolve_local_path(self, storage_key: str) -> Optional[Path]:
        target = self._safe_path(storage_key)
        return target if target.is_file() else None

    def generate_presigned_get_url(
        self,
        storage_key: str,
        *,
        expires_in_seconds: int = 360,
        response_content_type: Optional[str] = None,
        response_content_disposition: Optional[str] = None,
    ) -> Optional[str]:
        # En disco local no existe URL externa firmada; la API indica entrega por proxy autenticado.
        self._safe_path(storage_key)
        return None


class R2StorageBackend:
    """Almacenamiento privado en Cloudflare R2 (API S3) con carpetas aisladas por tienda."""

    def __init__(
        self,
        endpoint_url: Optional[str] = None,
        access_key_id: Optional[str] = None,
        secret_access_key: Optional[str] = None,
        bucket_name: Optional[str] = None,
        region_name: Optional[str] = None,
    ) -> None:
        self.endpoint_url = endpoint_url or settings.r2_endpoint
        self.access_key_id = (access_key_id or settings.R2_ACCESS_KEY_ID or "").strip()
        self.secret_access_key = (secret_access_key or settings.R2_SECRET_ACCESS_KEY or "").strip()
        self.bucket_name = (bucket_name or settings.R2_BUCKET_NAME or "").strip()
        self.region_name = (region_name or settings.R2_REGION or "auto").strip()

        if not all([self.endpoint_url, self.access_key_id, self.secret_access_key, self.bucket_name]):
            raise ValueError(
                "Configuración R2 incompleta: verifica R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY y R2_BUCKET_NAME en .env."
            )

        self._client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
            region_name=self.region_name,
            config=BotoConfig(
                signature_version="s3v4",
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
                max_pool_connections=25,
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

    def save_bytes(
        self,
        storage_key: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        key = _validate_object_key(storage_key)
        if not key.startswith("tenants/"):
            raise ValueError("En R2 todo archivo debe guardarse dentro de 'tenants/<tenant_id>/...'.")
        self._client.put_object(
            Bucket=self.bucket_name,
            Key=key,
            Body=content,
            ContentType=content_type,
        )

    def read_bytes(self, storage_key: str) -> bytes:
        key = _validate_object_key(storage_key)
        try:
            response = self._client.get_object(Bucket=self.bucket_name, Key=key)
            return response["Body"].read()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise FileNotFoundError(key) from exc
            raise

    def delete_file(self, storage_key: str) -> None:
        key = _validate_object_key(storage_key)
        self._client.delete_object(Bucket=self.bucket_name, Key=key)

    def resolve_local_path(self, storage_key: str) -> Optional[Path]:
        return None

    def generate_presigned_get_url(
        self,
        storage_key: str,
        *,
        expires_in_seconds: int = 360,
        response_content_type: Optional[str] = None,
        response_content_disposition: Optional[str] = None,
    ) -> Optional[str]:
        """Genera una URL firmada S3v4 de corta vida (60..600s) para lectura privada en R2."""
        key = _validate_object_key(storage_key)
        if not key.startswith("tenants/"):
            raise ValueError("Solo se pueden firmar objetos bajo el prefijo privado 'tenants/<tenant_id>/...'.")
        ttl = max(60, min(600, int(expires_in_seconds)))
        params: dict[str, str] = {
            "Bucket": self.bucket_name,
            "Key": key,
        }
        if response_content_type:
            params["ResponseContentType"] = response_content_type
        if response_content_disposition:
            params["ResponseContentDisposition"] = response_content_disposition
        return str(
            self._client.generate_presigned_url(
                ClientMethod="get_object",
                Params=params,
                ExpiresIn=ttl,
            )
        )


def create_configured_storage_backend() -> StorageBackend:
    if settings.STORAGE_BACKEND == "r2":
        return R2StorageBackend()
    return LocalDiskStorageBackend()


storage_backend: StorageBackend = create_configured_storage_backend()
