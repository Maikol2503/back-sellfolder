import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app.core.rate_limit import RedisSlidingWindowRateLimiter, SlidingWindowRateLimiter
from app.modules.fulfillment.sse import FulfillmentStreamBroker


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register_owner(client: TestClient, email: str, store_name: str) -> dict:
    res = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "Password123",
            "full_name": "Propietario",
            "store_name": store_name,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def test_keyset_cursor_pagination_across_products_sales_shipments_and_audit(
    client: TestClient,
) -> None:
    owner = _register_owner(client, "cursor_owner@example.com", "Tienda Cursores")
    hdr = _auth_header(owner["tokens"]["access_token"])

    # 1. Crear 5 productos y recorrerlos de 2 en 2 usando cursor (sin duplicados ni saltos)
    created_product_ids: list[str] = []
    for idx in range(5):
        p = client.post(
            "/api/products",
            headers=hdr,
            json={"code": f"CUR-{idx}", "name": f"Prenda {idx}"},
        )
        assert p.status_code == 201
        created_product_ids.append(p.json()["id"])

    seen_products: list[str] = []
    cursor = None
    pages = 0
    while True:
        url = "/api/products?limit=2" + (f"&cursor={cursor}" if cursor else "")
        res = client.get(url, headers=hdr)
        assert res.status_code == 200, res.text
        body = res.json()
        pages += 1
        seen_products.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if not body["has_more"]:
            assert cursor is None
            break
        assert cursor is not None

    assert pages == 3
    assert len(seen_products) == 5
    assert set(seen_products) == set(created_product_ids)

    # Cursor malformado -> 400
    assert client.get("/api/products?cursor=!!!invalid!!!", headers=hdr).status_code == 400

    # 2. Crear 4 ventas con sold_at escalonado -> recorrer /api/sales y /api/shipments por cursor
    base_time = datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc)
    created_sale_ids: list[str] = []
    for idx in range(4):
        s = client.post(
            "/api/sales",
            headers=hdr,
            json={
                "sale_code": f"S-CUR-{idx}",
                "is_external_product": True,
                "product_title_snapshot": f"Artículo externo {idx}",
                "marketplace_name": "Vinted",
                "sale_price": "20.00",
                "shipping_label_url": f"https://vinted.es/labels/s-cur-{idx}.pdf",
                "sold_at": (base_time + timedelta(minutes=idx)).isoformat(),
            },
        )
        assert s.status_code == 201, s.text
        created_sale_ids.append(s.json()["id"])

    seen_sales: list[str] = []
    cursor = None
    while True:
        url = "/api/sales?limit=2" + (f"&cursor={cursor}" if cursor else "")
        body = client.get(url, headers=hdr).json()
        seen_sales.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if not body["has_more"]:
            break
    assert len(seen_sales) == 4
    assert set(seen_sales) == set(created_sale_ids)
    # Orden DESC por sold_at
    assert seen_sales == list(reversed(created_sale_ids))

    seen_shipments: list[str] = []
    cursor = None
    while True:
        url = "/api/shipments?limit=2" + (f"&cursor={cursor}" if cursor else "")
        body = client.get(url, headers=hdr).json()
        seen_shipments.extend(item["sale_id"] for item in body["items"])
        cursor = body["next_cursor"]
        if not body["has_more"]:
            break
    assert len(seen_shipments) == 4
    assert set(seen_shipments) == set(created_sale_ids)

    # 3. Recorrer /api/audit por cursor sin duplicados
    seen_audit: list[str] = []
    cursor = None
    first_total = None
    while True:
        url = "/api/audit?limit=3" + (f"&cursor={cursor}" if cursor else "")
        body = client.get(url, headers=hdr).json()
        if first_total is None:
            first_total = body["total"]
        seen_audit.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if not body["has_more"]:
            break
    assert first_total is not None and first_total >= 9
    assert len(seen_audit) == len(set(seen_audit)) == first_total


def test_redis_distributed_rate_limiter_enforces_limit_and_falls_back_gracefully() -> None:
    class _FakeRedis:
        def __init__(self) -> None:
            self.hits: dict[str, list[int]] = {}
            self.should_fail = False

        def eval(self, _script, _numkeys, key, now_ms, window_ms, limit, _member):
            if self.should_fail:
                raise ConnectionError("Redis unreachable")
            bucket = [t for t in self.hits.get(key, []) if t > now_ms - window_ms]
            if len(bucket) >= limit:
                self.hits[key] = bucket
                return [0, 30]
            bucket.append(now_ms)
            self.hits[key] = bucket
            return [1, 0]

        def scan_iter(self, match=None):
            return list(self.hits.keys())

        def delete(self, *keys):
            for k in keys:
                self.hits.pop(k, None)

    fake_redis = _FakeRedis()
    limiter = RedisSlidingWindowRateLimiter(fake_redis, fallback=SlidingWindowRateLimiter())

    limiter.check("login:1.2.3.4", limit=2, window_seconds=60)
    limiter.check("login:1.2.3.4", limit=2, window_seconds=60)
    with pytest.raises(HTTPException) as exc_info:
        limiter.check("login:1.2.3.4", limit=2, window_seconds=60)
    assert exc_info.value.status_code == 429
    assert exc_info.value.headers is not None
    assert exc_info.value.headers["Retry-After"] == "30"

    limiter.reset()
    assert fake_redis.hits == {}

    # Si Redis cae temporalmente, degrada al fallback local sin romper la API
    fake_redis.should_fail = True
    limiter.check("login:5.6.7.8", limit=1, window_seconds=60)
    with pytest.raises(HTTPException) as exc_fallback:
        limiter.check("login:5.6.7.8", limit=1, window_seconds=60)
    assert exc_fallback.value.status_code == 429


def test_fulfillment_sse_stream_endpoint_and_tenant_isolation(client: TestClient) -> None:
    owner = _register_owner(client, "sse_owner@example.com", "Tienda SSE")
    hdr = _auth_header(owner["tokens"]["access_token"])

    # Sin auth -> 401
    assert client.get("/api/shipments/stream?max_events=1").status_code == 401

    # Con auth -> emite evento connected en formato text/event-stream
    res = client.get("/api/shipments/stream?max_events=1", headers=hdr)
    assert res.status_code == 200
    assert "text/event-stream" in res.headers.get("content-type", "")
    assert "event: connected" in res.text

    # Aislamiento estricto por tenant en el broker SSE
    async def _verify_broker_isolation() -> None:
        broker = FulfillmentStreamBroker()
        gen_a = broker.event_generator("tenant-a", heartbeat_seconds=1.0, max_events=2)
        gen_b = broker.event_generator("tenant-b", heartbeat_seconds=0.05, max_events=2)

        first_a = await gen_a.__anext__()
        first_b = await gen_b.__anext__()
        assert "event: connected" in first_a
        assert "event: connected" in first_b

        delivered = broker.notify("tenant-a", "sale_created", sale_id="s-1", shipment_id="sh-1")
        assert delivered == 1

        second_a = await gen_a.__anext__()
        assert "event: queue_updated" in second_a
        assert '"sale_created"' in second_a

        # tenant-b solo recibe keepalive, nunca el evento de tenant-a
        second_b = await gen_b.__anext__()
        assert ": keepalive" in second_b

    asyncio.run(_verify_broker_isolation())
