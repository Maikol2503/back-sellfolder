from fastapi.testclient import TestClient


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_taken_vs_published_workflow_and_catalog_filters(client: TestClient) -> None:
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "pub_owner@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Publicados",
        },
    ).json()
    hdr_owner = _auth_header(owner["tokens"]["access_token"])

    inv1 = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Inv1", "invited_email": "pub_emp1@example.com"},
    ).json()
    emp1 = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv1["invite_token"],
            "email": "pub_emp1@example.com",
            "password": "Password123",
            "full_name": "Ana",
        },
    ).json()
    hdr_emp1 = _auth_header(emp1["tokens"]["access_token"])

    inv2 = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Inv2", "invited_email": "pub_emp2@example.com"},
    ).json()
    emp2 = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv2["invite_token"],
            "email": "pub_emp2@example.com",
            "password": "Password123",
            "full_name": "Luis",
        },
    ).json()
    hdr_emp2 = _auth_header(emp2["tokens"]["access_token"])

    garment = client.post("/api/products", headers=hdr_owner, json={"code": "9001"}).json()
    g1 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_owner, json={}).json()
    g2 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_owner, json={}).json()

    # 1. No se puede marcar como publicado un grupo que aún no está apartado (409)
    unreserved = client.post(
        f"/api/folders/{g1['id']}/publish",
        headers=hdr_emp1,
        json={"is_published": True},
    )
    assert unreserved.status_code == 409

    # 2. Ana aparta el Grupo 1 -> aparece en "Mis apartados" (is_published=false) y NO en "Mis publicados"
    take_res = client.post(f"/api/folders/{g1['id']}/take", headers=hdr_emp1)
    assert take_res.status_code == 200
    assert take_res.json()["is_published"] is False

    mine_pending = client.get(
        "/api/products?status=available&taken_by_user_id=me&is_published=false",
        headers=hdr_emp1,
    ).json()
    mine_published = client.get(
        "/api/products?status=available&taken_by_user_id=me&is_published=true",
        headers=hdr_emp1,
    ).json()
    assert mine_pending["total"] == 1
    assert mine_published["total"] == 0

    # 3. Otro invitado (Luis) no puede marcar como publicado ni liberar el grupo apartado por Ana (403)
    forbidden = client.post(
        f"/api/folders/{g1['id']}/publish",
        headers=hdr_emp2,
        json={"is_published": True},
    )
    assert forbidden.status_code == 403

    forbidden_release = client.post(
        f"/api/folders/{g1['id']}/release",
        headers=hdr_emp2,
    )
    assert forbidden_release.status_code == 403

    # 4. Ana marca su Grupo 1 como "Ya publicado" -> sale de "Mis apartados" y pasa a "Mis publicados"
    pub_res = client.post(
        f"/api/folders/{g1['id']}/publish",
        headers=hdr_emp1,
        json={"is_published": True},
    )
    assert pub_res.status_code == 200
    assert pub_res.json()["is_published"] is True
    assert pub_res.json()["published_at"] is not None

    mine_pending_after = client.get(
        "/api/products?status=available&taken_by_user_id=me&is_published=false",
        headers=hdr_emp1,
    ).json()
    mine_published_after = client.get(
        "/api/products?status=available&taken_by_user_id=me&is_published=true",
        headers=hdr_emp1,
    ).json()
    assert mine_pending_after["total"] == 0
    assert mine_published_after["total"] == 1
    assert mine_published_after["items"][0]["id"] == garment["id"]

    # 5. Si Ana libera el Grupo 1, se limpia automáticamente is_published y published_at
    rel_res = client.post(f"/api/folders/{g1['id']}/release", headers=hdr_emp1)
    assert rel_res.status_code == 200
    assert rel_res.json()["is_taken"] is False
    assert rel_res.json()["is_published"] is False
    assert rel_res.json()["published_at"] is None


def test_mine_filter_orders_by_latest_taken_with_cursor(client: TestClient) -> None:
    owner = client.post(
        "/api/auth/register",
        json={
            "email": "order_owner@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda Orden",
        },
    ).json()
    hdr_owner = _auth_header(owner["tokens"]["access_token"])

    inv = client.post(
        "/api/team/invitations",
        headers=hdr_owner,
        json={"label": "Inv", "invited_email": "order_ana@example.com"},
    ).json()
    ana = client.post(
        "/api/team/invitations/accept-register",
        json={
            "token": inv["invite_token"],
            "email": "order_ana@example.com",
            "password": "Password123",
            "full_name": "Ana",
        },
    ).json()
    hdr_ana = _auth_header(ana["tokens"]["access_token"])

    p1 = client.post("/api/products", headers=hdr_owner, json={"code": "ORD-A"}).json()
    p2 = client.post("/api/products", headers=hdr_owner, json={"code": "ORD-B"}).json()
    p3 = client.post("/api/products", headers=hdr_owner, json={"code": "ORD-C"}).json()
    f1 = client.post(f"/api/products/{p1['id']}/folders", headers=hdr_owner, json={}).json()
    f2 = client.post(f"/api/products/{p2['id']}/folders", headers=hdr_owner, json={}).json()
    f3 = client.post(f"/api/products/{p3['id']}/folders", headers=hdr_owner, json={}).json()

    # Ana aparta en orden: A, luego B, luego C
    assert client.post(f"/api/folders/{f1['id']}/take", headers=hdr_ana).status_code == 200
    assert client.post(f"/api/folders/{f2['id']}/take", headers=hdr_ana).status_code == 200
    assert client.post(f"/api/folders/{f3['id']}/take", headers=hdr_ana).status_code == 200

    # Orden esperado: el más reciente primero -> C, B, A
    listed = client.get(
        "/api/products?status=available&taken_by_user_id=me&is_published=false",
        headers=hdr_ana,
    ).json()
    assert [i["id"] for i in listed["items"]] == [p3["id"], p2["id"], p1["id"]]

    # Paginación con cursor sobre el mismo filtro (limit=2): C,B -> luego A
    page1 = client.get(
        "/api/products?status=available&taken_by_user_id=me&is_published=false&limit=2",
        headers=hdr_ana,
    ).json()
    assert [i["id"] for i in page1["items"]] == [p3["id"], p2["id"]]
    assert page1["has_more"] is True and page1["next_cursor"]

    page2 = client.get(
        "/api/products?status=available&taken_by_user_id=me&is_published=false&limit=2"
        f"&cursor={page1['next_cursor']}",
        headers=hdr_ana,
    ).json()
    assert [i["id"] for i in page2["items"]] == [p1["id"]]
    assert page2["has_more"] is False
