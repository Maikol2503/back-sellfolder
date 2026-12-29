import pytest

from app.services.storage_service import (
    R2StorageBackend,
    build_tenant_photo_key,
    verify_key_belongs_to_tenant,
)


def test_per_tenant_folder_key_and_isolation() -> None:
    key = build_tenant_photo_key(
        tenant_id="11111111-1111-1111-1111-111111111111",
        product_id="22222222-2222-2222-2222-222222222222",
        folder_id="33333333-3333-3333-3333-333333333333",
        file_uuid="44444444-4444-4444-4444-444444444444",
        extension="jpg",
    )
    assert key == (
        "tenants/11111111-1111-1111-1111-111111111111/"
        "products/22222222-2222-2222-2222-222222222222/"
        "folders/33333333-3333-3333-3333-333333333333/"
        "44444444-4444-4444-4444-444444444444.jpg"
    )

    # La tienda propietaria tiene permiso
    verify_key_belongs_to_tenant(key, "11111111-1111-1111-1111-111111111111")

    # Otra tienda intentando leer la ruta es bloqueada
    with pytest.raises(PermissionError):
        verify_key_belongs_to_tenant(key, "99999999-9999-9999-9999-999999999999")

    # Path traversal en segmentos bloqueado
    with pytest.raises(ValueError):
        build_tenant_photo_key("../otro", "g1", "grp1", "u1", "jpg")


def test_r2_storage_backend_client_init_and_prefix_guard() -> None:
    r2 = R2StorageBackend(
        endpoint_url="https://dummy-account.r2.cloudflarestorage.com",
        access_key_id="dummy_key",
        secret_access_key="dummy_secret",
        bucket_name="sellfolder-photos",
        region_name="auto",
    )
    with pytest.raises(ValueError):
        r2.save_bytes("suelto_en_raiz.jpg", b"abc", "image/jpeg")
    with pytest.raises(ValueError):
        r2.save_bytes("tenants/t1/../../escape.jpg", b"abc", "image/jpeg")

    # Presigned URL de corta vida (SigV4) solo permitida bajo tenants/<tenant_id>/...
    signed_url = r2.generate_presigned_get_url(
        "tenants/t1/products/p1/folders/f1/thumbs/abc.webp",
        expires_in_seconds=360,
        response_content_type="image/webp",
    )
    assert signed_url is not None
    assert "X-Amz-Signature=" in signed_url
    assert "X-Amz-Expires=360" in signed_url
    assert "tenants/t1/products/p1/folders/f1/thumbs/abc.webp" in signed_url

    with pytest.raises(ValueError):
        r2.generate_presigned_get_url("publico/sin_tenant.webp")
