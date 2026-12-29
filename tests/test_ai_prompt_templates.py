import importlib.util
import io
from pathlib import Path
from typing import Any

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, event, text

from app.core.ai_defaults import DEFAULT_VINTED_AI_PROMPT
from app.core.config import settings
from app.services import ai_service


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 120), (50, 100, 180)).save(buf, format="JPEG")
    return buf.getvalue()


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "c8e1a5d34f79_create_ai_prompt_templates_table.py"
    )
    spec = importlib.util.spec_from_file_location("mig_c8e1a5d34f79", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ai_prompt_templates_selection_and_dynamic_attributes_injection(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-fake-key")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-flash-lite-latest")

    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "tpl_owner_a@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Plantillas A",
        },
    ).json()
    owner_b = client.post(
        "/api/auth/register",
        json={
            "email": "tpl_owner_b@example.com",
            "password": "Password123",
            "full_name": "Ajeno",
            "store_name": "Tienda Plantillas B",
        },
    ).json()
    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    # 1. Al listar por primera vez se garantiza la plantilla por defecto de la tienda
    initial_list = client.get("/api/ai-templates", headers=hdr_a).json()
    assert initial_list["total"] == 1
    default_tpl = initial_list["items"][0]
    assert default_tpl["is_default"] is True
    assert default_tpl["is_active"] is True
    assert default_tpl["prompt_text"] == DEFAULT_VINTED_AI_PROMPT

    # 2. Crear una segunda plantilla para canal Wallapop
    wallapop_prompt = (
        "Eres un redactor conciso para Wallapop. "
        "Primera línea título comercial directo y luego una descripción breve con datos clave."
    )
    tpl_wallapop_res = client.post(
        "/api/ai-templates",
        headers=hdr_a,
        json={
            "name": "Wallapop Rápido",
            "channel_type": "wallapop",
            "prompt_text": wallapop_prompt,
            "is_default": False,
        },
    )
    assert tpl_wallapop_res.status_code == 201
    tpl_wallapop = tpl_wallapop_res.json()

    # Aislamiento multi-tenant: Tienda B no puede ver ni usar la plantilla de Tienda A
    assert client.get("/api/ai-templates", headers=hdr_b).json()["total"] == 1

    # 3. Crear atributos dinámicos (select y number) y asignarlos al producto
    client.post(
        "/api/attributes",
        headers=hdr_a,
        json={
            "entity_type": "product",
            "code": "material",
            "label": "Material",
            "data_type": "select",
            "options": [{"value": "lino", "label": "Lino 100%"}],
        },
    )
    client.post(
        "/api/attributes",
        headers=hdr_a,
        json={
            "entity_type": "product",
            "code": "ram_gb",
            "label": "Memoria RAM",
            "data_type": "number",
            "unit": "GB",
        },
    )

    prod = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "AI-ATTR-1", "name": "Camisa Lino"},
    ).json()
    client.put(
        f"/api/products/{prod['id']}/attributes",
        headers=hdr_a,
        json={
            "values": [
                {"attribute_code": "material", "option_value": "lino"},
                {"attribute_code": "ram_gb", "value_number": "16"},
            ]
        },
    )

    fld = client.post(f"/api/products/{prod['id']}/folders", headers=hdr_a, json={}).json()
    client.post(
        f"/api/folders/{fld['id']}/photos",
        headers=hdr_a,
        files=[("files", ("foto.jpg", _make_jpeg(), "image/jpeg"))],
    )

    captured: list[dict[str, Any]] = []

    def _fake_gemini(url: str, headers: dict[str, str], payload: dict[str, Any]) -> httpx.Response:
        captured.append(payload)
        return httpx.Response(
            status_code=200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "Camisa Lino Premium\n\nDescripción generada con plantilla."}
                            ]
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(ai_service, "_gemini_http_post", _fake_gemini)

    # 4. Generar sin template_id -> usa plantilla por defecto e inyecta atributos dinámicos
    res_default = client.post(f"/api/folders/{fld['id']}/generate-ai", headers=hdr_a)
    assert res_default.status_code == 200
    assert captured[0]["system_instruction"]["parts"][0]["text"] == DEFAULT_VINTED_AI_PROMPT
    user_text_0 = [p["text"] for p in captured[0]["contents"][0]["parts"] if "text" in p][0]
    assert "Material: Lino 100%" in user_text_0
    assert "Memoria RAM: 16 GB" in user_text_0

    # 5. Generar eligiendo explícitamente plantilla Wallapop -> usa prompt_text de Wallapop
    res_wallapop = client.post(
        f"/api/folders/{fld['id']}/generate-ai",
        headers=hdr_a,
        json={"template_id": tpl_wallapop["id"]},
    )
    assert res_wallapop.status_code == 200
    assert captured[1]["system_instruction"]["parts"][0]["text"] == wallapop_prompt

    # 6. Preview con archivos locales + template_id + product_id también usa la plantilla e inyecta atributos
    res_preview = client.post(
        "/api/folders/generate-ai-preview",
        headers=hdr_a,
        files=[("files", ("preview.jpg", _make_jpeg(), "image/jpeg"))],
        data={
            "product_id": prod["id"],
            "template_id": tpl_wallapop["id"],
        },
    )
    assert res_preview.status_code == 200
    assert captured[2]["system_instruction"]["parts"][0]["text"] == wallapop_prompt
    user_text_2 = [p["text"] for p in captured[2]["contents"][0]["parts"] if "text" in p][0]
    assert "Material: Lino 100%" in user_text_2

    # 7. Anti-IDOR: Tienda B no puede usar el template_id de Tienda A (404)
    prod_b = client.post("/api/products", headers=hdr_b, json={"code": "B1"}).json()
    fld_b = client.post(f"/api/products/{prod_b['id']}/folders", headers=hdr_b, json={}).json()
    client.post(
        f"/api/folders/{fld_b['id']}/photos",
        headers=hdr_b,
        files=[("files", ("foto_b.jpg", _make_jpeg(), "image/jpeg"))],
    )
    cross_res = client.post(
        f"/api/folders/{fld_b['id']}/generate-ai",
        headers=hdr_b,
        json={"template_id": tpl_wallapop["id"]},
    )
    assert cross_res.status_code == 404

    # 8. Borrar la plantilla por defecto promueve la siguiente plantilla activa como default
    assert client.delete(f"/api/ai-templates/{default_tpl['id']}", headers=hdr_a).status_code == 204
    after_del = client.get("/api/ai-templates", headers=hdr_a).json()
    assert after_del["total"] == 1
    assert after_del["items"][0]["id"] == tpl_wallapop["id"]
    assert after_del["items"][0]["is_default"] is True


def test_alembic_migration_c8e1a5d34f79_migrates_custom_prompt_and_is_idempotent(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "ai_templates_migration.sqlite"
    engine = create_engine(f"sqlite:///{db_file}")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE tenants (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE tenant_settings ("
                "id VARCHAR(36) PRIMARY KEY, "
                "tenant_id VARCHAR(36) NOT NULL, "
                "ai_custom_prompt TEXT, "
                "updated_by_user_id VARCHAR(36))"
            )
        )
        conn.execute(text("INSERT INTO users (id) VALUES ('u1')"))
        conn.execute(text("INSERT INTO tenants (id) VALUES ('t_custom'), ('t_default')"))
        conn.execute(
            text(
                "INSERT INTO tenant_settings (id, tenant_id, ai_custom_prompt, updated_by_user_id) "
                "VALUES "
                "('ts1', 't_custom', 'Prompt personalizado de tienda 1 con más de 20 caracteres.', 'u1'), "
                "('ts2', 't_default', NULL, NULL)"
            )
        )

    mig = _load_migration_module()

    def _run(fn) -> None:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    _run(mig.upgrade)
    with engine.connect() as conn:
        rows = {
            r[0]: (r[1], r[2], bool(r[3]), bool(r[4]))
            for r in conn.execute(
                text(
                    "SELECT tenant_id, name, prompt_text, is_default, is_active "
                    "FROM ai_prompt_templates"
                )
            ).fetchall()
        }

    assert rows["t_custom"] == (
        "Plantilla personalizada",
        "Prompt personalizado de tienda 1 con más de 20 caracteres.",
        True,
        True,
    )
    assert rows["t_default"] == (
        "Vinted (Por defecto)",
        DEFAULT_VINTED_AI_PROMPT,
        True,
        True,
    )

    # Idempotencia
    _run(mig.upgrade)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM ai_prompt_templates")).scalar() == 2

    # Downgrade limpio
    _run(mig.downgrade)
    assert "ai_prompt_templates" not in sa.inspect(engine).get_table_names()
