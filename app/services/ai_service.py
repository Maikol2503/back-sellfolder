import base64
from concurrent.futures import ThreadPoolExecutor
import io
import logging
import re
import time
from typing import Any, Callable, Optional

from fastapi import HTTPException, status
import httpx
from PIL import Image, ImageDraw, ImageOps
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.ai_defaults import DEFAULT_VINTED_AI_PROMPT
from app.core.config import settings
from app.repositories.ai_prompt_template_repository import AiPromptTemplateRepository
from app.repositories.attribute_repository import AttributeRepository
from app.repositories.folder_repository import FolderRepository
from app.repositories.product_repository import ProductRepository
from app.repositories.tenant_settings_repository import TenantSettingsRepository
from app.schemas.catalog import AIGenerateFolderResponse
from app.services import storage_service
from app.services.attribute_service import to_product_attribute_value_read
from app.services.storage_service import (
    StorageBackend,
    verify_key_belongs_to_tenant,
)

logger = logging.getLogger("sellfolder.ai")

# Límites optimizados para leer todas las fotos de la carpeta (hasta 20) en collages de 4 fotos a resolución real
MAX_AI_PHOTOS_PER_REQUEST = 20
COLLAGE_PHOTOS_PER_SHEET = 4
SINGLE_PHOTO_MAX_PX = 1600      # Conserva resolución real de subida (hasta 1600 px) para leer etiquetas con nitidez
COLLAGE_MAX_CELL_PX = 1600      # Tope por casilla: fotos ya comprimidas (<=1600 px) entran 1:1 sin pérdida
COLLAGE_GAP_PX = 12
JPEG_AI_QUALITY = 86
JPEG_AI_SUBSAMPLING = 0         # 4:4:4 para mantener máxima nitidez en textos pequeños de etiquetas

_IGNORED_PLACEHOLDERS = {
    "",
    "-",
    "—",
    "n/a",
    "na",
    "none",
    "❌",
    "[marca]",
    "[talla]",
    "sin marca",
    "sin talla",
    "no visible",
    "no aparece",
    "no especificada",
    "no especificado",
    "desconocida",
    "desconocido",
}

_BRAND_RE = re.compile(r"(?:𝗠𝗮𝗿𝗰𝗮|Marca)\s*:\s*(.+)", re.IGNORECASE)
_SIZE_RE = re.compile(r"(?:𝗧𝗮𝗹𝗹𝗮|Talla)\s*:\s*(.+)", re.IGNORECASE)

# Cliente HTTP persistente (reutiliza conexión TLS para ahorrar latencia) con retries=0 ESTRICTO
_GEMINI_HTTP_CLIENT = httpx.Client(
    timeout=httpx.Timeout(connect=6.0, read=35.0, write=20.0, pool=6.0),
    transport=httpx.HTTPTransport(retries=0),
)


def _to_clean_rgb(img: Image.Image) -> Image.Image:
    transposed = ImageOps.exif_transpose(img)
    if transposed.mode in ("RGBA", "LA") or (
        transposed.mode == "P" and "transparency" in transposed.info
    ):
        alpha_src = transposed.convert("RGBA")
        bg = Image.new("RGB", alpha_src.size, (255, 255, 255))
        bg.paste(alpha_src, mask=alpha_src.split()[3])
        return bg
    if transposed.mode != "RGB":
        return transposed.convert("RGB")
    return transposed


def _reduce_single_photo_for_ai(raw_bytes: bytes) -> tuple[bytes, str]:
    """
    Mantiene la resolución real de la foto (hasta 1600 px) con Lanczos y JPEG 4:4:4
    para que las etiquetas de marca, talla y composición sean completamente legibles.
    """
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = _to_clean_rgb(img)
        w, h = rgb.size
        longest = max(w, h)
        if longest > SINGLE_PHOTO_MAX_PX:
            scale = SINGLE_PHOTO_MAX_PX / float(longest)
            new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
            rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        rgb.save(
            buf,
            format="JPEG",
            quality=JPEG_AI_QUALITY,
            subsampling=JPEG_AI_SUBSAMPLING,
            optimize=True,
        )
        return buf.getvalue(), "image/jpeg"


def _decode_and_fit_cell(raw_bytes: bytes) -> Image.Image:
    """Decodifica cada foto conservando su resolución real (solo limita si supera 1600 px)."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = _to_clean_rgb(img)
        w, h = rgb.size
        if max(w, h) > COLLAGE_MAX_CELL_PX:
            return ImageOps.contain(
                rgb,
                (COLLAGE_MAX_CELL_PX, COLLAGE_MAX_CELL_PX),
                Image.Resampling.LANCZOS,
            )
        return rgb


def _compose_collage_sheet(
    fitted_cells: list[Image.Image],
    start_index: int = 1,
) -> tuple[bytes, str]:
    """
    Une entre 2 y 4 fotos en un collage 2x1 o 2x2 conservando su resolución real
    sin recortar bordes y con JPEG 4:4:4 para máxima nitidez en etiquetas y medidas.
    """
    count = len(fitted_cells)
    if count <= 2:
        cols, rows = 2, 1
    else:
        cols, rows = 2, 2

    cell_w = max(img.width for img in fitted_cells)
    cell_h = max(img.height for img in fitted_cells)

    canvas_w = cols * cell_w + (cols + 1) * COLLAGE_GAP_PX
    canvas_h = rows * cell_h + (rows + 1) * COLLAGE_GAP_PX
    canvas = Image.new("RGB", (canvas_w, canvas_h), (226, 232, 240))
    draw = ImageDraw.Draw(canvas)

    for idx, fitted in enumerate(fitted_cells):
        col = idx % cols
        row = idx // cols
        cell_x = COLLAGE_GAP_PX + col * (cell_w + COLLAGE_GAP_PX)
        cell_y = COLLAGE_GAP_PX + row * (cell_h + COLLAGE_GAP_PX)

        draw.rectangle(
            [cell_x, cell_y, cell_x + cell_w - 1, cell_y + cell_h - 1],
            fill=(255, 255, 255),
        )

        paste_x = cell_x + (cell_w - fitted.width) // 2
        paste_y = cell_y + (cell_h - fitted.height) // 2
        canvas.paste(fitted, (paste_x, paste_y))

        label = str(start_index + idx)
        pill_w = 24 if len(label) == 1 else 32
        draw.rectangle(
            [cell_x + 8, cell_y + 8, cell_x + 8 + pill_w, cell_y + 30],
            fill=(15, 23, 42),
        )
        draw.text((cell_x + 15, cell_y + 13), label, fill=(255, 255, 255))

    buf = io.BytesIO()
    canvas.save(
        buf,
        format="JPEG",
        quality=JPEG_AI_QUALITY,
        subsampling=JPEG_AI_SUBSAMPLING,
        optimize=True,
    )
    return buf.getvalue(), "image/jpeg"


def build_ai_visual_payloads(
    raw_photos: list[tuple[bytes, str]],
) -> tuple[list[tuple[bytes, str]], bool]:
    """
    Flujo en memoria orientado a nitidez de etiquetas:
    1) Conserva la resolución real de cada foto (hasta 1600 px, sin pérdida).
    2) Si hay 2 o más fotos, las agrupa en collage(s) de hasta 4 fotos (2x2).
    """
    if len(raw_photos) == 1:
        raw_bytes, mime = raw_photos[0]
        try:
            reduced_bytes, reduced_mime = _reduce_single_photo_for_ai(raw_bytes)
            return [(reduced_bytes, reduced_mime)], False
        except Exception:
            return [(raw_bytes, mime)], False

    cells: list[Image.Image] = []
    for raw_bytes, _mime in raw_photos:
        try:
            cells.append(_decode_and_fit_cell(raw_bytes))
        except Exception:
            continue

    if not cells:
        return [(raw_photos[0][0], raw_photos[0][1])], False

    if len(cells) == 1:
        buf = io.BytesIO()
        cells[0].save(
            buf,
            format="JPEG",
            quality=JPEG_AI_QUALITY,
            subsampling=JPEG_AI_SUBSAMPLING,
            optimize=True,
        )
        return [(buf.getvalue(), "image/jpeg")], False

    payloads: list[tuple[bytes, str]] = []
    used_collage = False

    for offset in range(0, len(cells), COLLAGE_PHOTOS_PER_SHEET):
        chunk = cells[offset : offset + COLLAGE_PHOTOS_PER_SHEET]
        if len(chunk) == 1:
            buf = io.BytesIO()
            chunk[0].save(
                buf,
                format="JPEG",
                quality=JPEG_AI_QUALITY,
                subsampling=JPEG_AI_SUBSAMPLING,
                optimize=True,
            )
            payloads.append((buf.getvalue(), "image/jpeg"))
        else:
            payloads.append(_compose_collage_sheet(chunk, start_index=offset + 1))
            used_collage = True

    return payloads, used_collage


def _clean_extracted_value(raw: Optional[str], max_len: int) -> Optional[str]:
    if not raw:
        return None
    val = raw.strip().strip("*_\"'`[] ")
    if not val or val.lower() in _IGNORED_PLACEHOLDERS:
        return None
    return val[:max_len]


def _normalize_text_compare(value: Optional[str]) -> str:
    if not value:
        return ""
    return " ".join(value.strip().lower().split())


def _ensure_ai_draft_differs_from_siblings(
    title: str,
    description: str,
    used_titles: set[str],
    used_descriptions: set[str],
    folder_number: int,
) -> tuple[str, str]:
    """
    Red de seguridad local (sin llamadas extra a la IA): si por casualidad el modelo devolviera
    exactamente el mismo título o descripción que otro grupo del producto, varía el orden de
    keywords finales o hashtags para garantizar que nunca sean idénticos.
    """
    out_title = title
    if out_title and _normalize_text_compare(out_title) in used_titles:
        words = out_title.split()
        if len(words) >= 5:
            # Mantiene marca/prenda al inicio y talla al final, rotando keywords intermedias
            middle = words[3:-1]
            if len(middle) >= 2:
                rotated = list(reversed(middle))
                candidate = " ".join(words[:3] + rotated + [words[-1]])
                if _normalize_text_compare(candidate) not in used_titles:
                    out_title = candidate
        if _normalize_text_compare(out_title) in used_titles:
            alt_style = "retro" if "retro" not in out_title.lower() else "casual"
            if len(words) >= 2:
                candidate = " ".join(words[:-1] + [alt_style, words[-1]])[:180]
            else:
                candidate = f"{out_title} {alt_style}".strip()[:180]
            out_title = candidate

    out_desc = description
    if out_desc and _normalize_text_compare(out_desc) in used_descriptions:
        lines = out_desc.splitlines()
        # Si la última línea son hashtags, invierte su orden; si no, varía el emoji/apertura
        if lines and lines[-1].strip().startswith("#"):
            tags = lines[-1].strip().split()
            if len(tags) >= 2:
                lines[-1] = " ".join(reversed(tags))
                out_desc = "\n".join(lines)
        if _normalize_text_compare(out_desc) in used_descriptions:
            alt_emojis = ["✨", "🌿", "🔹", "🖤", "🤍", "🧥"]
            pick = alt_emojis[folder_number % len(alt_emojis)]
            out_desc = f"{pick} {out_desc}".strip()[:5000]

    return out_title, out_desc


def parse_ai_listing_output(raw_text: str) -> tuple[str, str, Optional[str], Optional[str]]:
    cleaned = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()

    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()

    blocks = re.split(r"\n\s*\n", cleaned, maxsplit=1)
    if len(blocks) == 2:
        raw_title_block, raw_desc = blocks[0].strip(), blocks[1].strip()
    else:
        lines = cleaned.split("\n", 1)
        raw_title_block = lines[0].strip()
        raw_desc = lines[1].strip() if len(lines) > 1 else ""

    title_line = " ".join(raw_title_block.splitlines()).strip().strip("\"'")
    title_line = re.sub(
        r"^(?:t[íi]tulo|title|1[\.\)])\s*:?\s*",
        "",
        title_line,
        flags=re.IGNORECASE,
    ).strip()

    # Red de seguridad: máximo 95 caracteres, solo la primera letra en mayúscula
    # y sin palabras repetidas (corrige desvíos del modelo aunque falle el prompt).
    words = title_line.split()
    seen: set[str] = set()
    deduped_words: list[str] = []
    for word in words:
        key = word.lower()
        if key not in seen:
            seen.add(key)
            deduped_words.append(word)
    title_line = " ".join(deduped_words).lower()
    if title_line:
        title_line = title_line[0].upper() + title_line[1:]
    if len(title_line) > 95:
        # Conserva la última palabra (la talla, que el prompt pide al final) al recortar
        words = title_line.split()
        if len(words) >= 2 and len(words[-1]) <= 8:
            last = words[-1]
            head = title_line[: 95 - len(last) - 1].rsplit(" ", 1)[0]
            title_line = (f"{head} {last}" if head else title_line[:95]).strip()
        else:
            cut = title_line[:95].rsplit(" ", 1)[0]
            title_line = (cut or title_line[:95]).strip()

    description = raw_desc[:5000].strip()

    brand_match = _BRAND_RE.search(cleaned)
    size_match = _SIZE_RE.search(cleaned)
    detected_brand = _clean_extracted_value(brand_match.group(1) if brand_match else None, 80)
    detected_size = _clean_extracted_value(size_match.group(1) if size_match else None, 40)

    return title_line, description, detected_brand, detected_size


def _gemini_http_post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> httpx.Response:
    """Ejecuta ESTRICTAMENTE UNA SOLA petición HTTP a Gemini (retries=0, cero reintentos)."""
    return _GEMINI_HTTP_CLIENT.post(url, headers=headers, json=payload)


class AIService:
    """
    Flujo ultra-rápido de generación IA:
    1. Reduce tamaño de fotos en memoria (y genera collage si hay >=2 fotos).
    2. Manda 1 SOLA consulta con thinkingLevel="MINIMAL" (cero reintentos si falla).
    3. Devuelve borrador al frontend SIN escribir ni guardar nada en base de datos.
    """

    def __init__(
        self,
        db: Session,
        storage: Optional[StorageBackend] = None,
        http_post: Optional[Callable[..., httpx.Response]] = None,
    ) -> None:
        self.db = db
        self.storage = storage or storage_service.storage_backend
        self._http_post = http_post
        self.products = ProductRepository(db)
        self.folders = FolderRepository(db)
        self.tenant_settings = TenantSettingsRepository(db)
        self.ai_templates = AiPromptTemplateRepository(db)
        self.attributes = AttributeRepository(db)

    def _get_store_prompt(
        self,
        tenant_id: str,
        template_id: Optional[str] = None,
    ) -> str:
        if template_id and template_id.strip():
            tpl = self.ai_templates.get_by_id(tenant_id, template_id.strip())
            if tpl is None or not tpl.is_active:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Plantilla de IA no encontrada o inactiva en este espacio.",
                )
            return tpl.prompt_text

        default_tpl = self.ai_templates.get_default_active(tenant_id)
        if default_tpl is not None and (default_tpl.prompt_text or "").strip():
            return default_tpl.prompt_text.strip()

        cfg = self.tenant_settings.get_by_tenant_id(tenant_id)
        custom = (cfg.ai_custom_prompt or "").strip() if cfg is not None else ""
        return custom if custom else DEFAULT_VINTED_AI_PROMPT

    def _call_gemini_once(
        self,
        system_prompt: str,
        parts: list[dict[str, Any]],
    ) -> str:
        api_key = (settings.GEMINI_API_KEY or "").strip()
        if not api_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="La IA no está configurada todavía en el servidor (falta GEMINI_API_KEY).",
            )

        model_name = (settings.GEMINI_MODEL or "gemini-flash-latest").strip()
        if model_name.startswith("models/"):
            model_name = model_name[len("models/") :]

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"

        gen_config: dict[str, Any] = {
            "temperature": 0.1,
            "maxOutputTokens": 8000,
        }
        # Razonamiento ligero solo en niveles aceptados por cada familia:
        # Gemini 2.5 usa thinkingBudget, flash-lite acepta MINIMAL y flash-latest (3.8) acepta LOW.
        # LOW en 3.8-flash: ~3x más rápido, sin tokens de pensamiento y misma calidad.
        if "gemini-2.5" in model_name:
            gen_config["thinkingConfig"] = {"thinkingBudget": 512}
        elif "flash-lite" in model_name:
            gen_config["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
        elif "flash-latest" in model_name:
            gen_config["thinkingConfig"] = {"thinkingLevel": "LOW"}

        payload: dict[str, Any] = {
            "system_instruction": {
                "parts": [{"text": system_prompt}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": parts,
                }
            ],
            "generationConfig": gen_config,
        }
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }

        t0 = time.monotonic()
        try:
            if self._http_post is not None:
                response = self._http_post(url, headers=headers, payload=payload)
            else:
                response = _gemini_http_post(url, headers=headers, payload=payload)
        except httpx.TimeoutException:
            logger.warning("Gemini single-attempt timeout after %.2fs", time.monotonic() - t0)
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="La IA tardó demasiado. No se reintentó para no gastar saldo; pulsa de nuevo para reintentar.",
            )
        except httpx.HTTPError as exc:
            logger.warning("Gemini single-attempt network error (%s)", exc.__class__.__name__)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Error de conexión con la IA. Pulsa de nuevo para volver a intentarlo.",
            )

        elapsed = time.monotonic() - t0
        if response.status_code == 429:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Límite temporal de consultas alcanzado. Espera unos segundos y vuelve a intentarlo.",
            )

        if response.status_code != 200:
            logger.warning(
                "Gemini single-request returned HTTP %s in %.2fs",
                response.status_code,
                elapsed,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="No se pudo generar con IA. Pulsa de nuevo para volver a intentarlo.",
            )

        try:
            data = response.json()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Respuesta inválida de la IA. Pulsa de nuevo para volver a intentarlo.",
            )

        candidates = data.get("candidates") or []
        if not candidates:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="La IA no devolvió texto para estas fotos. Vuelve a intentarlo.",
            )

        content_parts = (candidates[0].get("content") or {}).get("parts") or []
        text_chunks = [
            str(part.get("text", ""))
            for part in content_parts
            if not part.get("thought") and part.get("text")
        ]
        final_text = "\n".join(text_chunks).strip()
        if not final_text:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="La IA devolvió una respuesta vacía. Vuelve a intentarlo.",
            )

        logger.info("Gemini generated draft in %.2fs using model=%s", elapsed, model_name)
        return final_text

    def _read_photo_bytes_safe(self, tenant_id: str, storage_key: str, mime_type: str) -> Optional[tuple[bytes, str]]:
        verify_key_belongs_to_tenant(storage_key, tenant_id)
        try:
            return self.storage.read_bytes(storage_key), mime_type
        except FileNotFoundError:
            return None

    def generate_folder_details(
        self,
        ctx: AuthContext,
        folder_id: str,
        extra_instructions: Optional[str] = None,
        template_id: Optional[str] = None,
    ) -> AIGenerateFolderResponse:
        folder = self.folders.get_by_id(ctx.tenant.id, folder_id, include_trashed=False)
        if folder is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Carpeta no encontrada.",
            )

        product = self.products.get_by_id(ctx.tenant.id, folder.product_id)
        if product is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Producto no encontrado.",
            )

        active_photos = sorted(
            [p for p in (folder.photos or []) if p.deleted_at is None],
            key=lambda p: (p.position, p.created_at),
        )
        if not active_photos:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Sube primero al menos una foto en esta carpeta para generar con IA.",
            )

        selected_photos = active_photos[:MAX_AI_PHOTOS_PER_REQUEST]

        if len(selected_photos) == 1:
            one = self._read_photo_bytes_safe(
                ctx.tenant.id,
                selected_photos[0].storage_key,
                selected_photos[0].mime_type or "image/jpeg",
            )
            raw_loaded_photos = [one] if one is not None else []
        else:
            max_workers = min(6, len(selected_photos))
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = [
                    pool.submit(
                        self._read_photo_bytes_safe,
                        ctx.tenant.id,
                        p.storage_key,
                        p.mime_type or "image/jpeg",
                    )
                    for p in selected_photos
                ]
                raw_loaded_photos = [res for f in futures if (res := f.result()) is not None]

        if not raw_loaded_photos:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No se pudieron leer las fotos de esta carpeta. Vuelve a intentarlo.",
            )

        return self._generate_from_loaded_photos(
            ctx=ctx,
            raw_loaded_photos=raw_loaded_photos,
            brand_hint=product.brand,
            size_hint=product.size,
            product_id=product.id,
            folder_id=folder.id,
            folder_number=folder.folder_number,
            extra_instructions=extra_instructions,
            template_id=template_id,
        )

    def generate_preview_from_uploads(
        self,
        ctx: AuthContext,
        raw_loaded_photos: list[tuple[bytes, str]],
        brand_hint: Optional[str] = None,
        size_hint: Optional[str] = None,
        product_id: Optional[str] = None,
        folder_id: Optional[str] = None,
        extra_instructions: Optional[str] = None,
        template_id: Optional[str] = None,
    ) -> AIGenerateFolderResponse:
        """Genera título y descripción desde fotos recién seleccionadas antes de guardarlas."""
        loaded = list(raw_loaded_photos[:MAX_AI_PHOTOS_PER_REQUEST])
        folder_number = 1

        if folder_id and not folder_id.startswith("draft-"):
            folder = self.folders.get_by_id(ctx.tenant.id, folder_id, include_trashed=False)
            if folder is not None:
                folder_number = folder.folder_number
                if not product_id:
                    product_id = folder.product_id
                remaining = MAX_AI_PHOTOS_PER_REQUEST - len(loaded)
                if remaining > 0:
                    active_photos = sorted(
                        [p for p in (folder.photos or []) if p.deleted_at is None],
                        key=lambda p: (p.position, p.created_at),
                    )[:remaining]
                    for p in active_photos:
                        one = self._read_photo_bytes_safe(
                            ctx.tenant.id,
                            p.storage_key,
                            p.mime_type or "image/jpeg",
                        )
                        if one is not None:
                            loaded.append(one)

        if not loaded:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Adjunta al menos una foto válida para generar con IA.",
            )

        return self._generate_from_loaded_photos(
            ctx=ctx,
            raw_loaded_photos=loaded,
            brand_hint=brand_hint,
            size_hint=size_hint,
            product_id=product_id,
            folder_id=folder_id,
            folder_number=folder_number,
            extra_instructions=extra_instructions,
            template_id=template_id,
        )

    def _generate_from_loaded_photos(
        self,
        ctx: AuthContext,
        raw_loaded_photos: list[tuple[bytes, str]],
        brand_hint: Optional[str] = None,
        size_hint: Optional[str] = None,
        product_id: Optional[str] = None,
        folder_id: Optional[str] = None,
        folder_number: int = 1,
        extra_instructions: Optional[str] = None,
        template_id: Optional[str] = None,
    ) -> AIGenerateFolderResponse:
        visual_payloads, used_collage = build_ai_visual_payloads(raw_loaded_photos)
        parts: list[dict[str, Any]] = [
            {
                "inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(img_bytes).decode("ascii"),
                }
            }
            for img_bytes, mime in visual_payloads
        ]

        hints: list[str] = []
        if brand_hint and brand_hint.strip():
            hints.append(f"Marca anotada: {brand_hint.strip()}")
        if size_hint and size_hint.strip():
            hints.append(f"Talla anotada: {size_hint.strip()}")

        dynamic_attr_hints: list[str] = []
        if product_id and not product_id.startswith("draft-"):
            attr_rows = self.attributes.list_product_values(ctx.tenant.id, product_id)
            for attr_row in attr_rows:
                attr_read = to_product_attribute_value_read(attr_row)
                if attr_read.display_value:
                    dynamic_attr_hints.append(
                        f"{attr_read.attribute_label}: {attr_read.display_value}"
                    )

        if used_collage:
            user_prompt = (
                f"Las {len(raw_loaded_photos)} fotos de ESTE MISMO producto individual se han unido "
                f"en collage(s) con casillas numeradas (1 a {len(raw_loaded_photos)}). Todas las casillas "
                "muestran distintos ángulos, detalles, medidas o etiquetas de UNA ÚNICA unidad/producto "
                "(NO es un lote de varios productos). Analiza todas las casillas del collage y genera el "
                "contenido siguiendo estrictamente las reglas y el orden exigido."
            )
        else:
            user_prompt = (
                "Analiza la foto adjunta de este producto "
                "(vista general, detalles, etiquetas de marca, talla, composición y medidas si aparecen) "
                "y genera el contenido siguiendo estrictamente las reglas y el orden exigido."
            )

        user_prompt += (
            "\n\n⚠️ REGLA DE LECTURA EXACTA DE ETIQUETAS (MARCA, TALLA Y COMPOSICIÓN): "
            "Inspecciona con atención todas las fotos de etiquetas interiores y exteriores antes de responder. "
            "Copia la MARCA y la TALLA exactamente como aparecen impresas en la etiqueta (si hay varias "
            "equivalencias de talla, prioriza la talla EU / estándar visible sin confundirlas). "
            "Al indicar la composición o el tejido, solo añade porcentajes (%) si puedes leer cada número "
            "con 100% de seguridad en la etiqueta; si no estás 100% seguro de los números, escribe únicamente "
            "el nombre de los materiales sin números ni símbolo % (ej: 'Algodón y poliéster'). "
            "Nunca adivines ni inventes marca, talla o material si no se ven claramente."
        )

        if hints:
            user_prompt += "\nDatos ya anotados en la ficha (úsalos si coinciden con las fotos): " + " · ".join(hints)

        if dynamic_attr_hints:
            user_prompt += (
                "\nAtributos técnicos/específicos del producto (úsalos fielmente sin inventar datos): "
                + " · ".join(dynamic_attr_hints)
            )

        cleaned_extra = (extra_instructions or "").strip()
        if cleaned_extra:
            user_prompt += (
                "\n\n📌 INDICACIONES ESPECÍFICAS DEL USUARIO PARA ESTA PRENDA (tenlas muy en cuenta): "
                f"{cleaned_extra}"
            )

        sibling_folders = []
        if product_id and not product_id.startswith("draft-"):
            all_folders, _ = self.folders.list_for_product(
                tenant_id=ctx.tenant.id,
                product_id=product_id,
                include_trashed=False,
                limit=50,
                offset=0,
            )
            sibling_folders = [
                f for f in all_folders
                if f.id != folder_id and ((f.title or "").strip() or (f.description or "").strip())
            ]
        used_titles = {_normalize_text_compare(f.title) for f in sibling_folders if (f.title or "").strip()}
        used_descriptions = {
            _normalize_text_compare(f.description)
            for f in sibling_folders
            if (f.description or "").strip()
        }

        if sibling_folders:
            anti_dup_lines = [
                "\n\n⚠️ REGLA ANTI-DUPLICADOS (VARIACIÓN OBLIGATORIA):",
                f"Estás redactando la variante para la Carpeta {folder_number} de un producto que YA tiene estas otras carpetas:",
            ]
            for sib in sibling_folders[:6]:
                sib_title = (sib.title or "").strip()
                sib_desc_preview = " ".join((sib.description or "").strip().splitlines()[:3])[:220]
                if sib_title:
                    anti_dup_lines.append(f"- Carpeta {sib.folder_number} título prohibido repetir: {sib_title}")
                if sib_desc_preview:
                    anti_dup_lines.append(
                        f"- Carpeta {sib.folder_number} inicio de descripción prohibido repetir: {sib_desc_preview}"
                    )
            anti_dup_lines.append(
                "PROHIBIDO devolver el mismo título o la misma descripción. "
                "IMPORTANTE: los datos reales y atributos del producto (marca, talla, composición/materiales "
                "y sus porcentajes, estado, color y detalles técnicos) DEBEN mantenerse EXACTAMENTE IGUALES "
                "en todas las carpetas porque es la misma prenda; NUNCA alteres ni cambies la composición "
                "ni los atributos para diferenciar una carpeta de otra. "
                "Varía ÚNICAMENTE la redacción: cambia el orden o sinónimos en el título, usa otro emoji "
                "inicial, redacta la descripción con otras palabras y varía los hashtags finales."
            )
            user_prompt += "\n".join(anti_dup_lines)

        parts.append({"text": user_prompt})

        store_prompt = self._get_store_prompt(ctx.tenant.id, template_id=template_id)
        raw_output = self._call_gemini_once(system_prompt=store_prompt, parts=parts)
        title, description, detected_brand, detected_size = parse_ai_listing_output(raw_output)

        if sibling_folders:
            title, description = _ensure_ai_draft_differs_from_siblings(
                title=title,
                description=description,
                used_titles=used_titles,
                used_descriptions=used_descriptions,
                folder_number=folder_number,
            )

        if not title and not description:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="No se pudo interpretar la respuesta de la IA. Vuelve a intentarlo.",
            )

        return AIGenerateFolderResponse(
            title=title,
            description=description,
            brand=detected_brand,
            size=detected_size,
        )
