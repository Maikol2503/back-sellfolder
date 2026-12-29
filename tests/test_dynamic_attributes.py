import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
import sqlalchemy as sa
from sqlalchemy import create_engine, event, text

from app.db.base import Base
import app.models  # noqa: F401


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _load_migration_module():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "b1d6e3a89c42_create_dynamic_attributes_tables.py"
    )
    spec = importlib.util.spec_from_file_location("mig_b1d6e3a89c42", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dynamic_attributes_select_number_bool_date_filtering_and_isolation(
    client: TestClient,
) -> None:
    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "attr_owner_a@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Tech & Moda",
        },
    ).json()
    owner_b = client.post(
        "/api/auth/register",
        json={
            "email": "attr_owner_b@example.com",
            "password": "Password123",
            "full_name": "Ajeno",
            "store_name": "Tienda Ajena",
        },
    ).json()

    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    # 1. Crear atributo 'select' (material) y 'number' (ram_gb) y 'boolean' y 'date'
    attr_material = client.post(
        "/api/attributes",
        headers=hdr_a,
        json={
            "entity_type": "product",
            "code": "material",
            "label": "Material",
            "data_type": "select",
            "position": 1,
            "options": [
                {"value": "algodon", "label": "Algodón", "position": 1},
                {"value": "aluminio", "label": "Aluminio", "position": 2},
            ],
        },
    )
    assert attr_material.status_code == 201
    mat_body = attr_material.json()
    assert len(mat_body["options"]) == 2

    attr_ram = client.post(
        "/api/attributes",
        headers=hdr_a,
        json={
            "entity_type": "product",
            "code": "ram_gb",
            "label": "Memoria RAM",
            "data_type": "number",
            "unit": "GB",
            "position": 2,
        },
    )
    assert attr_ram.status_code == 201

    attr_waterproof = client.post(
        "/api/attributes",
        headers=hdr_a,
        json={
            "entity_type": "product",
            "code": "waterproof",
            "label": "Impermeable",
            "data_type": "boolean",
            "position": 3,
        },
    )
    assert attr_waterproof.status_code == 201

    attr_release = client.post(
        "/api/attributes",
        headers=hdr_a,
        json={
            "entity_type": "product",
            "code": "release_date",
            "label": "Fecha lanzamiento",
            "data_type": "date",
            "position": 4,
        },
    )
    assert attr_release.status_code == 201

    # Unicidad por (tenant_id, entity_type, code)
    dup_attr = client.post(
        "/api/attributes",
        headers=hdr_a,
        json={
            "entity_type": "product",
            "code": "ram_gb",
            "label": "Duplicado",
            "data_type": "number",
        },
    )
    assert dup_attr.status_code == 409

    # Aislamiento multi-tenant: Tienda B no ve los atributos de Tienda A y puede crear su propio 'ram_gb'
    assert client.get("/api/attributes", headers=hdr_b).json()["total"] == 0
    assert (
        client.post(
            "/api/attributes",
            headers=hdr_b,
            json={
                "entity_type": "product",
                "code": "ram_gb",
                "label": "RAM Tienda B",
                "data_type": "number",
            },
        ).status_code
        == 201
    )

    # 2. Crear 2 productos en Tienda A y asignar valores tipados
    p1 = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "LAP-16", "name": "Portátil Pro 16"},
    ).json()
    p2 = client.post(
        "/api/products",
        headers=hdr_a,
        json={"code": "CAM-01", "name": "Camiseta Algodón"},
    ).json()

    set_p1 = client.put(
        f"/api/products/{p1['id']}/attributes",
        headers=hdr_a,
        json={
            "values": [
                {"attribute_code": "material", "option_value": "aluminio"},
                {"attribute_code": "ram_gb", "value_number": "16"},
                {"attribute_code": "waterproof", "value_bool": False},
                {"attribute_code": "release_date", "value_date": "2025-05-10"},
            ]
        },
    )
    assert set_p1.status_code == 200
    p1_attrs = {a["attribute_code"]: a for a in set_p1.json()}
    assert p1_attrs["material"]["display_value"] == "Aluminio"
    assert p1_attrs["ram_gb"]["display_value"] == "16 GB"
    assert p1_attrs["waterproof"]["display_value"] == "No"
    assert p1_attrs["release_date"]["display_value"] == "2025-05-10"

    set_p2 = client.put(
        f"/api/products/{p2['id']}/attributes",
        headers=hdr_a,
        json={
            "values": [
                {"attribute_code": "material", "option_value": "algodon"},
                {"attribute_code": "ram_gb", "value_number": "8"},
                {"attribute_code": "waterproof", "value_bool": True},
                {"attribute_code": "release_date", "value_date": "2023-03-01"},
            ]
        },
    )
    assert set_p2.status_code == 200

    # ProductDetailRead expone attributes automáticamente
    detail_p1 = client.get(f"/api/products/{p1['id']}", headers=hdr_a).json()
    assert len(detail_p1["attributes"]) == 4

    # Anti-IDOR: Tienda B no puede asignar atributos de Tienda A ni leer producto de Tienda A
    assert client.get(f"/api/products/{p1['id']}/attributes", headers=hdr_b).status_code == 404

    # 3. Filtrado SQL por atributos select, number (rango), boolean y date
    by_select = client.get("/api/products?attr=material:aluminio", headers=hdr_a).json()
    assert [item["code"] for item in by_select["items"]] == ["LAP-16"]

    by_ram_gte = client.get("/api/products?attr=ram_gb:gte:16", headers=hdr_a).json()
    assert [item["code"] for item in by_ram_gte["items"]] == ["LAP-16"]

    by_ram_lte = client.get("/api/products?attr=ram_gb:lte:8", headers=hdr_a).json()
    assert [item["code"] for item in by_ram_lte["items"]] == ["CAM-01"]

    by_combined = client.get(
        "/api/products?attr=material:algodon&attr=waterproof:true",
        headers=hdr_a,
    ).json()
    assert [item["code"] for item in by_combined["items"]] == ["CAM-01"]

    by_date = client.get("/api/products?attr=release_date:gte:2025-01-01", headers=hdr_a).json()
    assert [item["code"] for item in by_date["items"]] == ["LAP-16"]

    # 4. Eliminar una opción mantiene el registro product_attribute_values con option_id = NULL (ON DELETE SET NULL)
    aluminio_opt = next(o for o in mat_body["options"] if o["value"] == "aluminio")
    assert (
        client.delete(
            f"/api/attributes/{mat_body['id']}/options/{aluminio_opt['id']}",
            headers=hdr_a,
        ).status_code
        == 204
    )
    after_opt_del = {
        a["attribute_code"]: a
        for a in client.get(f"/api/products/{p1['id']}/attributes", headers=hdr_a).json()
    }
    assert after_opt_del["material"]["option_id"] is None


def test_dynamic_attributes_use_composite_indexes_in_explain() -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)

    with engine.connect() as conn:
        select_plan = " | ".join(
            str(r[-1])
            for r in conn.execute(
                text(
                    "EXPLAIN QUERY PLAN "
                    "SELECT product_id FROM product_attribute_values "
                    "WHERE tenant_id = 't1' AND attribute_id = 'a1' AND option_id = 'o1'"
                )
            ).fetchall()
        )
        assert "ix_pav_tenant_attr_option" in select_plan

        number_plan = " | ".join(
            str(r[-1])
            for r in conn.execute(
                text(
                    "EXPLAIN QUERY PLAN "
                    "SELECT product_id FROM product_attribute_values "
                    "WHERE tenant_id = 't1' AND attribute_id = 'a2' AND value_number >= 16"
                )
            ).fetchall()
        )
        assert "ix_pav_tenant_attr_number" in number_plan


def test_alembic_migration_b1d6e3a89c42_upgrade_idempotent_and_downgrade(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "dynamic_attrs_migration.sqlite"
    engine = create_engine(f"sqlite:///{db_file}")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE tenants (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE products ("
                "id VARCHAR(36) PRIMARY KEY, "
                "tenant_id VARCHAR(36) NOT NULL, "
                "FOREIGN KEY(tenant_id) REFERENCES tenants(id) ON DELETE CASCADE)"
            )
        )

    mig = _load_migration_module()

    def _run(fn) -> None:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                fn()

    _run(mig.upgrade)
    insp = sa.inspect(engine)
    tables = set(insp.get_table_names())
    assert {
        "attribute_definitions",
        "attribute_options",
        "product_attribute_values",
    }.issubset(tables)

    # Idempotencia
    _run(mig.upgrade)

    # Downgrade limpio
    _run(mig.downgrade)
    insp_after = sa.inspect(engine)
    tables_after = set(insp_after.get_table_names())
    assert "product_attribute_values" not in tables_after
    assert "attribute_options" not in tables_after
    assert "attribute_definitions" not in tables_after
