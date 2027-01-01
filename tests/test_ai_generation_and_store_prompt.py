import base64
import io
from typing import Any

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app.core.ai_defaults import DEFAULT_VINTED_AI_PROMPT
from app.core.config import settings
from app.services import ai_service


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_sample_jpeg(
    color: tuple[int, int, int] = (40, 90, 160),
    width: int = 2048,
    height: int = 2048,
) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


SAMPLE_AI_RESPONSE_TEXT = """Nike Sportswear Sudadera Sweatshirt Hoodie Hombre Homme Algodon Coton Invierno Streetwear Oversize L

🔵 Sudadera de corte oversize en tejido afelpado de algodón grueso muy cálido para invierno.
Capucha con cordón ajustable y bolsillo canguro frontal con bordado en el pecho.

• 🏷 𝗠𝗮𝗿𝗰𝗮: Nike
• 📐 𝗧𝗮𝗹𝗹𝗮: L
• 👌 𝗘𝘀𝘁𝗮𝗱𝗼: Muy bueno
• 🧵 𝗗𝗲𝘀𝗽𝗲𝗿𝗳𝗲𝗰𝘁𝗼𝘀: ❌
• 🚚 𝗘𝗻𝘃𝗶𝗼: 24-48h

📏 𝗠𝗲𝗱𝗶𝗱𝗮𝘀 aproximadas: En las fotos
📲 Contesto rápido
📩 Pregunta sin compromiso

🛍 Puedes crear un lote y ahorrar en envío

⚠️ Importante: No se aceptan devoluciones por motivos de talla o ajuste, ya que todas las medidas están especificadas en la descripción. Solo se aceptará una devolución si se comprueba que las medidas proporcionadas son incorrectas.

#streetwear #oversize #hoodie #sweatshirt #winter #warm #casual #menswear"""


def test_fast_collage_draft_only_until_save_and_strict_single_attempt(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-flash-lite-latest")

    owner_a = client.post(
        "/api/auth/register",
        json={
            "email": "ai_store_a@example.com",
            "password": "Password123",
            "full_name": "Maikol",
            "store_name": "Tienda A",
        },
    ).json()
    owner_b = client.post(
        "/api/auth/register",
        json={
            "email": "ai_store_b@example.com",
            "password": "Password123",
            "full_name": "Socio",
            "store_name": "Tienda B",
        },
    ).json()

    hdr_a = _auth_header(owner_a["tokens"]["access_token"])
    hdr_b = _auth_header(owner_b["tokens"]["access_token"])

    # 1. Prompt por defecto por tienda
    cfg_a = client.get("/api/settings", headers=hdr_a).json()
    assert cfg_a["is_default_ai_prompt"] is True
    assert cfg_a["ai_prompt"] == DEFAULT_VINTED_AI_PROMPT

    # 2. Crear producto con Grupo 1 (6 fotos) y Grupo 2 (1 foto grande de 2048x2048)
    garment = client.post("/api/products", headers=hdr_a, json={}).json()
    g1 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_a, json={}).json()
    g2 = client.post(f"/api/products/{garment['id']}/folders", headers=hdr_a, json={}).json()

    assert client.post(f"/api/folders/{g1['id']}/generate-ai", headers=hdr_a).status_code == 400

    client.post(
        f"/api/folders/{g1['id']}/photos",
        headers=hdr_a,
        files=[
            ("files", ("front.jpg", _make_sample_jpeg((20, 40, 90), 1600, 2000), "image/jpeg")),
            ("files", ("back.jpg", _make_sample_jpeg((30, 50, 100), 1600, 2000), "image/jpeg")),
            ("files", ("brand_tag.jpg", _make_sample_jpeg((220, 220, 220), 1600, 2000), "image/jpeg")),
            ("files", ("size_tag.jpg", _make_sample_jpeg((200, 210, 220), 1600, 2000), "image/jpeg")),
            ("files", ("fabric_tag.jpg", _make_sample_jpeg((240, 240, 240), 1600, 2000), "image/jpeg")),
            ("files", ("measure.jpg", _make_sample_jpeg((180, 180, 160), 1600, 2000), "image/jpeg")),
        ],
    )
    client.post(
        f"/api/folders/{g2['id']}/photos",
        headers=hdr_a,
        files=[
            ("files", ("single_2048.jpg", _make_sample_jpeg((90, 20, 40), 2048, 2048), "image/jpeg")),
        ],
    )

    captured_calls: list[dict[str, Any]] = []

    def _fake_post_ok(
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> httpx.Response:
        captured_calls.append({"url": url, "headers": headers, "json": payload})
        return httpx.Response(
            status_code=200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Pensamiento interno que debe ignorarse"},
                                {"text": SAMPLE_AI_RESPONSE_TEXT},
                            ]
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(ai_service, "_gemini_http_post", _fake_post_ok)

    # 3. Grupo 1 (6 fotos): envía 2 collages de máx 4 fotos (4 + 2) a resolución real, y NO guarda en BD
    gen_res = client.post(f"/api/folders/{g1['id']}/generate-ai", headers=hdr_a)
    assert gen_res.status_code == 200
    assert len(captured_calls) == 1

    sent_payload = captured_calls[0]["json"]
    assert sent_payload["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    inline_images = [p for p in sent_payload["contents"][0]["parts"] if "inline_data" in p]
    assert len(inline_images) == 2  # 6 fotos agrupadas en 2 collages (4 + 2) sin aplastar resolución

    body = gen_res.json()
    assert body["title"].startswith("Nike sportswear sudadera sweatshirt hoodie")
    assert len(body["title"]) <= 95  # red de seguridad: recorte y minúsculas aplicados
    assert "🔵 Sudadera de corte oversize" in body["description"]
    assert body["brand"] == "Nike"
    assert body["size"] == "L"

    # REGLA CRÍTICA: La BD sigue vacía hasta que el usuario pulse "Guardar detalles" (PATCH)
    db_g1 = client.get(f"/api/folders/{g1['id']}", headers=hdr_a).json()
    assert db_g1["title"] == ""
    assert db_g1["description"] == ""
    db_garment = client.get(f"/api/products/{garment['id']}", headers=hdr_a).json()
    assert db_garment["brand"] is None
    assert db_garment["size"] is None

    # Cuando el usuario pulsa "Guardar detalles", entonces sí persiste en BD
    saved_g1 = client.patch(
        f"/api/folders/{g1['id']}",
        headers=hdr_a,
        json={"title": body["title"], "description": body["description"]},
    )
    assert saved_g1.status_code == 200
    assert saved_g1.json()["title"] == body["title"]

    # REGLA ANTI-DUPLICADOS VINTED: Grupo 2 NO puede guardar el mismo título ni la misma descripción que Grupo 1
    dup_title_res = client.patch(
        f"/api/folders/{g2['id']}",
        headers=hdr_a,
        json={"title": f"  {body['title'].upper()}  ", "description": "Otra descripción completamente distinta"},
    )
    assert dup_title_res.status_code == 409

    dup_desc_res = client.patch(
        f"/api/folders/{g2['id']}",
        headers=hdr_a,
        json={"title": "Otro título distinto para Grupo 2", "description": body["description"]},
    )
    assert dup_desc_res.status_code == 409

    # 4. Grupo 2 (1 sola foto de 2048x2048): SIEMPRE se reduce primero a <= 768 px, recibe la instrucción
    # anti-duplicados con los textos del Grupo 1, y nunca devuelve título ni descripción idénticos
    custom_prompt_a = "Eres un redactor exclusivo para Tienda A. Primera línea título, resto descripción."
    client.patch("/api/settings", headers=hdr_a, json={"ai_custom_prompt": custom_prompt_a})
    assert client.get("/api/settings", headers=hdr_b).json()["is_default_ai_prompt"] is True

    captured_calls.clear()
    gen_g2 = client.post(f"/api/folders/{g2['id']}/generate-ai", headers=hdr_a)
    assert gen_g2.status_code == 200
    assert len(captured_calls) == 1
    g2_user_text = [
        p["text"]
        for p in captured_calls[0]["json"]["contents"][0]["parts"]
        if "text" in p
    ][0]
    assert "REGLA ANTI-DUPLICADOS" in g2_user_text
    assert body["title"] in g2_user_text

    # Incluso cuando el mock devolvió el mismo texto crudo, la red de seguridad garantiza textos distintos
    g2_draft = gen_g2.json()
    assert g2_draft["title"].strip().lower() != body["title"].strip().lower()
    assert g2_draft["description"].strip().lower() != body["description"].strip().lower()

    # Y se puede guardar sin conflicto en Grupo 2
    save_g2_ok = client.patch(
        f"/api/folders/{g2['id']}",
        headers=hdr_a,
        json={"title": g2_draft["title"], "description": g2_draft["description"]},
    )
    assert save_g2_ok.status_code == 200
    g2_b64 = [
        p["inline_data"]["data"]
        for p in captured_calls[0]["json"]["contents"][0]["parts"]
        if "inline_data" in p
    ][0]
    with Image.open(io.BytesIO(base64.b64decode(g2_b64))) as sent_img:
        assert sent_img.size == (1600, 1600)  # Mantiene resolución real hasta 1600 px (2048 -> 1600)

    # 5. GARANTÍA ESTRICTA DE 1 SOLO INTENTO: si falla, hace 1 intento y corta de inmediato
    failed_attempts = 0

    def _fake_post_error(
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> httpx.Response:
        nonlocal failed_attempts
        failed_attempts += 1
        return httpx.Response(status_code=503, json={"error": {"message": "Overloaded"}})

    monkeypatch.setattr(ai_service, "_gemini_http_post", _fake_post_error)
    err_res = client.post(f"/api/folders/{g1['id']}/generate-ai", headers=hdr_a)
    assert err_res.status_code == 502
    assert failed_attempts == 1
