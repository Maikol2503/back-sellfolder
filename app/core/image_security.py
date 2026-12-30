from dataclasses import dataclass
import hashlib
import io
import re
from typing import Optional

from fastapi import HTTPException, status
from PIL import Image, ImageOps, UnidentifiedImageError

# Defensa contra bombas de descompresión (soporta hasta ~150 MP por foto individual)
MAX_IMAGE_PIXELS = 160_000_000
MAX_DIMENSION_PX = 20_000
MIN_DIMENSION_PX = 16
THUMB_MAX_DIMENSION_PX = 400
THUMB_WEBP_QUALITY = 76
SALE_ARCHIVE_MAX_DIMENSION_PX = 240
SALE_ARCHIVE_WEBP_QUALITY = 38
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


@dataclass
class ImageOptimizationOptions:
    """Parámetros de optimización sin pérdida visual configurables por tienda."""

    enabled: bool = True
    max_dimension_px: int = 1080  # 0 = mantener resolución original (1080px estilo Vinted ~60 KB)
    quality: int = 76  # 55..98 (76 + 4:2:0 logra ~50-90 KB con nitidez textil)
    output_format: str = "jpeg"  # "jpeg" | "webp" | "original"


@dataclass
class SanitizedImage:
    content: bytes
    mime_type: str
    extension: str
    width: int
    height: int
    original_width: int
    original_height: int
    sha256_hash: str


@dataclass
class SanitizedThumbnail:
    content: bytes
    mime_type: str
    extension: str
    width: int
    height: int


def _has_allowed_magic_bytes(raw_bytes: bytes) -> bool:
    """Verifica la firma binaria real del archivo (magic bytes), ignorando la extensión del cliente."""
    if len(raw_bytes) < 12:
        return False
    # JPEG: FF D8 FF
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return True
    # PNG: 89 50 4E 47 0D 0A 1A 0A
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    # WEBP: RIFF....WEBP
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return True
    return False


def sanitize_display_filename(raw_name: str) -> str:
    """Limpia el nombre original solo para referencia visual (jamás se usa como ruta en disco)."""
    base = raw_name.replace("\\", "/").split("/")[-1]
    cleaned = re.sub(r"[^\w.\- ()áéíóúÁÉÍÓÚñÑ]", "_", base).strip()
    return cleaned[:180] or "foto.jpg"


def _has_transparency(im: Image.Image) -> bool:
    return im.mode in {"RGBA", "LA"} or (im.mode == "P" and "transparency" in im.info)


def _flatten_onto_white_rgb(im: Image.Image) -> Image.Image:
    """Convierte a RGB componiendo cualquier transparencia sobre blanco puro de catálogo."""
    if _has_transparency(im):
        rgba = im.convert("RGBA")
        white_bg = Image.new("RGB", rgba.size, (255, 255, 255))
        white_bg.paste(rgba, mask=rgba.split()[3])
        return white_bg
    return im.convert("RGB")


def _encode_jpeg(rgb_img: Image.Image, quality: int, chroma_444: bool) -> bytes:
    buf = io.BytesIO()
    rgb_img.save(
        buf,
        format="JPEG",
        quality=quality,
        subsampling=0 if chroma_444 else 2,
        optimize=True,
        progressive=True,
    )
    return buf.getvalue()


def _build_thumbnail_from_image(
    transposed: Image.Image,
    max_dimension_px: int = THUMB_MAX_DIMENSION_PX,
    quality: int = THUMB_WEBP_QUALITY,
) -> SanitizedThumbnail:
    if _has_transparency(transposed):
        thumb_img = transposed.convert("RGBA")
    else:
        thumb_img = transposed.convert("RGB")

    thumb_img.thumbnail(
        (max_dimension_px, max_dimension_px),
        Image.Resampling.LANCZOS,
    )
    width, height = thumb_img.size
    buf = io.BytesIO()
    thumb_img.save(buf, format="WEBP", quality=quality, method=4)
    return SanitizedThumbnail(
        content=buf.getvalue(),
        mime_type="image/webp",
        extension="webp",
        width=width,
        height=height,
    )


def _sanitize_core(
    raw_bytes: bytes,
    options: Optional[ImageOptimizationOptions] = None,
    include_thumbnail: bool = False,
) -> tuple[SanitizedImage, Optional[SanitizedThumbnail]]:
    if not _has_allowed_magic_bytes(raw_bytes):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Formato no permitido. Solo se aceptan imágenes reales JPG, PNG o WEBP.",
        )

    opt = options or ImageOptimizationOptions()

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            detected_format = (img.format or "").upper()
            if detected_format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    detail="Formato de imagen no soportado.",
                )

            # Fuerza decodificación completa de píxeles (detecta archivos truncados o maliciosos)
            img.load()

            # Aplica orientación EXIF antes de borrar los metadatos
            transposed = ImageOps.exif_transpose(img)
            orig_width, orig_height = transposed.size

            if (
                orig_width < MIN_DIMENSION_PX
                or orig_height < MIN_DIMENSION_PX
                or orig_width > MAX_DIMENSION_PX
                or orig_height > MAX_DIMENSION_PX
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Dimensiones de imagen fuera de rango permitido "
                        f"({MIN_DIMENSION_PX}px - {MAX_DIMENSION_PX}px)."
                    ),
                )

            if (
                opt.enabled
                and opt.max_dimension_px > 0
                and max(orig_width, orig_height) > opt.max_dimension_px
            ):
                scale = opt.max_dimension_px / float(max(orig_width, orig_height))
                new_w = max(MIN_DIMENSION_PX, int(round(orig_width * scale)))
                new_h = max(MIN_DIMENSION_PX, int(round(orig_height * scale)))
                transposed = transposed.resize((new_w, new_h), Image.Resampling.LANCZOS)

            width, height = transposed.size

            if opt.enabled:
                quality = max(55, min(98, int(opt.quality)))
                fmt_pref = (opt.output_format or "jpeg").lower()
                if fmt_pref == "jpeg":
                    target_format = "JPEG"
                elif fmt_pref == "webp":
                    target_format = "WEBP"
                else:
                    target_format = detected_format
            else:
                quality = 95
                target_format = detected_format

            if target_format == "JPEG":
                rgb_img = _flatten_onto_white_rgb(transposed)
                use_chroma_444 = quality >= 90
                clean_bytes = _encode_jpeg(
                    rgb_img,
                    quality=quality,
                    chroma_444=use_chroma_444,
                )
                # Evita inflar el peso si el archivo de entrada ya pesaba menos que el JPEG de alta calidad
                if opt.enabled and len(clean_bytes) > len(raw_bytes) and (use_chroma_444 or quality > 84):
                    alt_bytes = _encode_jpeg(
                        rgb_img,
                        quality=min(quality, 84),
                        chroma_444=False,
                    )
                    if len(alt_bytes) < len(clean_bytes):
                        clean_bytes = alt_bytes
                mime_type, ext = "image/jpeg", "jpg"

            elif target_format == "WEBP":
                output = io.BytesIO()
                clean_img = (
                    transposed.convert("RGBA")
                    if _has_transparency(transposed)
                    else transposed.convert("RGB")
                )
                clean_img.save(output, format="WEBP", quality=quality, method=4)
                clean_bytes = output.getvalue()
                mime_type, ext = "image/webp", "webp"

            else:  # PNG limpio sin chunks EXIF/texto
                output = io.BytesIO()
                if transposed.mode not in {"RGB", "RGBA", "L", "LA"}:
                    clean_img = transposed.convert("RGBA")
                else:
                    clean_img = Image.new(transposed.mode, transposed.size)
                    clean_img.putdata(list(transposed.getdata()))
                clean_img.save(output, format="PNG", optimize=True, compress_level=6)
                clean_bytes = output.getvalue()
                mime_type, ext = "image/png", "png"

            digest = hashlib.sha256(clean_bytes).hexdigest()
            thumb = _build_thumbnail_from_image(transposed) if include_thumbnail else None

            sanitized = SanitizedImage(
                content=clean_bytes,
                mime_type=mime_type,
                extension=ext,
                width=width,
                height=height,
                original_width=orig_width,
                original_height=orig_height,
                sha256_hash=digest,
            )
            return sanitized, thumb
    except Image.DecompressionBombError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="La resolución de la imagen excede el límite de seguridad.",
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El archivo está dañado o no es una imagen válida.",
        ) from exc


def sanitize_and_strip_exif(
    raw_bytes: bytes,
    options: Optional[ImageOptimizationOptions] = None,
) -> SanitizedImage:
    """
    1. Comprueba magic bytes reales (JPEG, PNG o WEBP).
    2. Decodifica píxeles reales con Pillow para descartar archivos corruptos o scripts camuflados.
    3. Aplica la rotación EXIF en los píxeles (para que las fotos verticales del móvil no salgan giradas).
    4. Optimiza peso sin pérdida visual según la configuración de la tienda.
    5. Re-codifica desde cero eliminando 100% de metadatos EXIF, GPS, fecha y serie de cámara.
    """
    sanitized, _ = _sanitize_core(raw_bytes, options=options, include_thumbnail=False)
    return sanitized


def sanitize_and_create_thumbnail(
    raw_bytes: bytes,
    options: Optional[ImageOptimizationOptions] = None,
) -> tuple[SanitizedImage, SanitizedThumbnail]:
    """
    Optimiza la imagen principal y genera su miniatura WebP (400px) en una única decodificación
    en memoria, evitando decodificar dos veces los píxeles por cada foto subida.
    """
    sanitized, thumb = _sanitize_core(raw_bytes, options=options, include_thumbnail=True)
    assert thumb is not None
    return sanitized, thumb


def generate_webp_thumbnail(
    image_bytes: bytes,
    max_dimension_px: int = THUMB_MAX_DIMENSION_PX,
    quality: int = THUMB_WEBP_QUALITY,
) -> SanitizedThumbnail:
    """
    Genera una variante ligera WebP (máx. 400px manteniendo proporción, sin EXIF)
    pensada para listados móviles rápidos y entrega desde Cloudflare R2.
    """
    with Image.open(io.BytesIO(image_bytes)) as img:
        img.load()
        transposed = ImageOps.exif_transpose(img)
        return _build_thumbnail_from_image(
            transposed,
            max_dimension_px=max_dimension_px,
            quality=quality,
        )


def generate_ultra_light_archive_webp(
    image_bytes: bytes,
    max_dimension_px: int = SALE_ARCHIVE_MAX_DIMENSION_PX,
    quality: int = SALE_ARCHIVE_WEBP_QUALITY,
) -> SanitizedThumbnail:
    """
    Genera una miniatura de archivo de peso mínimo (~3-7 KB, máx. 240px WebP calidad baja)
    para conservar la referencia visual de una venta viva cuando su producto se borra definitivamente.
    """
    return generate_webp_thumbnail(
        image_bytes,
        max_dimension_px=max_dimension_px,
        quality=quality,
    )
