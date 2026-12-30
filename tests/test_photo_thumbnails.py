import importlib.util
import io
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from PIL import Image
import sqlalchemy as sa
from sqlalchemy import create_engine, text

from app.services import storage_service


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_large_jpeg(width: int = 1200, height: int = 1600) -> bytes:
    img = Image.new("RGB", (width, height), (35, 95, 175))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "e7a3c5d91b24_add_photo_thumb_storage_key.py"
    )
    spec = importlib.util.spec_from_file_location("mig_e7a3c5d91b24", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_upload_generates_webp_thumb_variant_and_empty_trash_deletes_both(
    client: TestClient,
) -> None:
    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "thumb_a@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Thumbs A",
        },
    ).json()
    owner_b = client.post(
        "/api/auth/register",
        json={
            "email": "thumb_b@example.com",
            "password": "Password123",
            "full_name": "Ajeno",
            "store_name": "Tienda Thumbs B",
        },
    ).json()
    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])
    tenant_a_id = owner_a["active_tenant"]["id"]

    prod = client.post("/api/products", headers=hdr_a, json={"code": "THB-1"}).json()
    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr_a, json={}).json()

    up = client.post(
        f"/api/folders/{fld['id']}/photos",
        headers=hdr_a,
        files=[("files", ("vestido.jpg", _make_large_jpeg(1200, 1600), "image/jpeg"))],
    )
    assert up.status_code == 201
    photo = up.json()[0]

    # 1. Verificar en disco/storage que existen full + thumbs/<uuid>.webp bajo tenants/<tenant_id>/...
    tenant_dir = storage_service.storage_backend.base_dir / "tenants" / tenant_a_id
    all_files = sorted(
        str(p.relative_to(storage_service.storage_backend.base_dir))
        for p in tenant_dir.rglob("*")
        if p.is_file()
    )
    assert len(all_files) == 2
    thumb_files = [f for f in all_files if "/thumbs/" in f and f.endswith(".webp")]
    full_files = [f for f in all_files if "/thumbs/" not in f]
    assert len(thumb_files) == 1
    assert len(full_files) == 1

    # 2. Variante 'thumb' devuelve WebP <= 400px manteniendo proporción 3:4 (300x400)
    thumb_res = client.get(f"/api/photos/{photo['id']}/file?variant=thumb", headers=hdr_a)
    assert thumb_res.status_code == 200
    assert thumb_res.headers["content-type"] == "image/webp"
    with Image.open(io.BytesIO(thumb_res.content)) as thumb_img:
        assert thumb_img.format == "WEBP"
        assert max(thumb_img.size) <= 400
        assert thumb_img.size == (300, 400)

    # Variante 'full' sigue devolviendo la foto optimizada completa (sin reescalar si ya es <= 1600px)
    full_res = client.get(f"/api/photos/{photo['id']}/file?variant=full", headers=hdr_a)
    assert full_res.status_code == 200
    with Image.open(io.BytesIO(full_res.content)) as full_img:
        assert max(full_img.size) == 1600

    # Anti-IDOR: otra tienda no puede acceder a ninguna variante ni a /url
    assert client.get(f"/api/photos/{photo['id']}/file?variant=thumb", headers=hdr_b).status_code == 404
    assert client.get(f"/api/photos/{photo['id']}/url?variant=thumb", headers=hdr_b).status_code == 404
    assert client.get(f"/api/photos/{photo['id']}/url?variant=thumb").status_code == 401

    # Endpoint /api/photos/{id}/url en almacenamiento local indica delivery='proxy' con TTL corto
    local_url_res = client.get(f"/api/photos/{photo['id']}/url?variant=thumb", headers=hdr_a)
    assert local_url_res.status_code == 200
    assert local_url_res.headers["cache-control"] == "private, no-store"
    local_meta = local_url_res.json()
    assert local_meta["delivery"] == "proxy"
    assert local_meta["variant"] == "thumb"
    assert local_meta["mime_type"] == "image/webp"
    assert 300 <= local_meta["expires_in"] <= 600

    # Con backend R2 (presigned URL real firmada), devuelve delivery='presigned' apuntando a thumbs/*.webp
    orig_presign = storage_service.storage_backend.generate_presigned_get_url
    try:
        storage_service.storage_backend.generate_presigned_get_url = (  # type: ignore[method-assign]
            lambda key, **kw: f"https://dummy.r2.cloudflarestorage.com/bucket/{key}?X-Amz-Signature=sig123&X-Amz-Expires=360"
        )
        r2_thumb_res = client.get(f"/api/photos/{photo['id']}/url?variant=thumb", headers=hdr_a)
        assert r2_thumb_res.status_code == 200
        r2_thumb = r2_thumb_res.json()
        assert r2_thumb["delivery"] == "presigned"
        assert r2_thumb["variant"] == "thumb"
        assert "/thumbs/" in r2_thumb["url"]
        assert "X-Amz-Signature=" in r2_thumb["url"]

        r2_full_res = client.get(f"/api/photos/{photo['id']}/url?variant=full", headers=hdr_a)
        assert r2_full_res.status_code == 200
        r2_full = r2_full_res.json()
        assert r2_full["delivery"] == "presigned"
        assert r2_full["variant"] == "full"
        assert "/thumbs/" not in r2_full["url"]
    finally:
        storage_service.storage_backend.generate_presigned_get_url = orig_presign  # type: ignore[method-assign]

    # 3. Enviar a papelera y vaciar papelera -> elimina BOTH full + thumb sin dejar huérfanos
    assert client.delete(f"/api/photos/{photo['id']}", headers=hdr_a).status_code == 204
    empty_res = client.delete("/api/photos/trash/empty", headers=hdr_a)
    assert empty_res.status_code == 200
    assert empty_res.json()["processed_count"] == 1

    remaining_files = [p for p in tenant_dir.rglob("*") if p.is_file()] if tenant_dir.exists() else []
    assert remaining_files == []


def test_alembic_migration_e7a3c5d91b24_upgrade_idempotent_and_downgrade(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "photo_thumb_migration.sqlite"
    engine = create_engine(f"sqlite:///{db_file}")

    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE photos ("
                "id VARCHAR(36) PRIMARY KEY, "
                "storage_key VARCHAR(255) NOT NULL)"
            )
        )

    mig = _load_migration_module()

    def _run(fn) -> None:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    _run(mig.upgrade)
    assert "thumb_storage_key" in {c["name"] for c in sa.inspect(engine).get_columns("photos")}

    # Idempotencia
    _run(mig.upgrade)

    # Downgrade limpio
    _run(mig.downgrade)
    assert "thumb_storage_key" not in {c["name"] for c in sa.inspect(engine).get_columns("photos")}


def test_parallel_batch_upload_preserves_order_and_prevents_orphan_files(
    client: TestClient,
) -> None:
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "batch_parallel@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Batch",
        },
    ).json()
    hdr = _auth_header(reg["tokens"]["access_token"])
    tenant_id = reg["active_tenant"]["id"]

    prod = client.post("/api/products", headers=hdr, json={"code": "BATCH-1"}).json()
    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr, json={}).json()

    # 1. Si un lote contiene un archivo corrupto, falla antes de subir nada a storage ni dejar filas en BD
    bad_batch = client.post(
        f"/api/folders/{fld['id']}/photos",
        headers=hdr,
        files=[
            ("files", ("ok_1.jpg", _make_large_jpeg(900, 1200), "image/jpeg")),
            ("files", ("corrupto.jpg", b"not-an-image-payload", "image/jpeg")),
            ("files", ("ok_2.jpg", _make_large_jpeg(800, 1000), "image/jpeg")),
        ],
    )
    assert bad_batch.status_code == 415
    tenant_dir = storage_service.storage_backend.base_dir / "tenants" / tenant_id
    orphan_files = [p for p in tenant_dir.rglob("*") if p.is_file()] if tenant_dir.exists() else []
    assert orphan_files == []

    # 2. Subida en lote de 6 fotos en una sola petición conserva orden exacto 1..6 y genera 12 objetos (6 full + 6 thumb)
    good_files = [
        ("files", (f"prenda_{i}.jpg", _make_large_jpeg(1000 + i * 20, 1300), "image/jpeg"))
        for i in range(1, 7)
    ]
    ok_batch = client.post(f"/api/folders/{fld['id']}/photos", headers=hdr, files=good_files)
    assert ok_batch.status_code == 201
    uploaded = ok_batch.json()
    assert len(uploaded) == 6
    assert [p["position"] for p in uploaded] == [1, 2, 3, 4, 5, 6]
    assert [p["original_filename"] for p in uploaded] == [f"prenda_{i}.jpg" for i in range(1, 7)]

    stored_files = [p for p in tenant_dir.rglob("*") if p.is_file()]
    assert len(stored_files) == 12
