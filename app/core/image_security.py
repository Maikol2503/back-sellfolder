from dataclasses import dataclass
import hashlib
import io
import re
from typing import Optional

from fastapi import HTTPException, status
from PIL import Image, ImageOps, UnidentifiedImageError

try:
    from PIL import ImageCms

    _SRGB_PROFILE = ImageCms.createProfile("sRGB")
    _SRGB_PROFILE_BYTES: Optional[bytes] = ImageCms.ImageCmsProfile(_SRGB_PROFILE).tobytes()
except Exception:
    ImageCms = None  # type: ignore[assignment]
    _SRGB_PROFILE = None
    _SRGB_PROFILE_BYTES = None

# Defensa contra bombas de descompresión (soporta hasta ~150 MP por foto individual)
MAX_IMAGE_PIXELS = 160_000_000
MAX_DIMENSION_PX = 20_000
MIN_DIMENSION_PX = 16
THUMB_MAX_DIMENSION_PX = 400
THUMB_WEBP_QUALITY = 76
SALE_ARCHIVE_MAX_DIMENSION_PX = 240
SALE_ARCHIVE_WEBP_QUALITY = 38
TARGET_MAX_JPEG_BYTES = 500 * 1024  # Tope objetivo para alta nitidez (300-500 KB)
MIN_ITERATIVE_JPEG_QUALITY = 82     # Piso mínimo de calidad en ajuste iterativo
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


@dataclass
class ImageOptimizationOptions:
    """Parámetros de optimización de alta nitidez configurables por tienda."""

    enabled: bool = True
    max_dimension_px: int = 1600  # 0 = mantener resolución original (1600px margen extra para Vinted)
    quality: int = 88  # 55..98 (85-90% + 4:4:4 conserva nitidez de etiquetas ~300-500 KB)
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


def _convert_to_srgb(im: Image.Image, icc_profile: Optional[bytes]) -> Image.Image:
    """
    Convierte los píxeles desde el perfil ICC incrustado (ej. Display P3 de iPhone/Android
    o Adobe RGB) al espacio estándar sRGB antes de descartar metadatos, evitando que los
    colores se vean apagados/opacos en web y marketplaces como Vinted.
    """
    if not icc_profile or ImageCms is None or _SRGB_PROFILE is None:
        return im
    try:
        src_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))
        target_mode = "RGBA" if _has_transparency(im) else "RGB"
        work = im if im.mode == target_mode else im.convert(target_mode)
        converted = ImageCms.profileToProfile(
            work,
            src_profile,
            _SRGB_PROFILE,
            renderingIntent=ImageCms.Intent.PERCEPTUAL,
            outputMode=target_mode,
        )
        return converted if converted is not None else im
    except Exception:
        return im


def _encode_jpeg(
    rgb_img: Image.Image,
    quality: int,
    subsampling: int = 0,
    icc_profile: Optional[bytes] = None,
) -> bytes:
    """
    Codifica JPEG limpio sin metadatos EXIF, conservando el perfil de color sRGB.
    subsampling: 0 = 4:4:4 (máxima nitidez en textos/etiquetas), 1 = 4:2:2, 2 = 4:2:0.
    """
    buf = io.BytesIO()
    save_kwargs: dict = {
        "format": "JPEG",
        "quality": quality,
        "subsampling": subsampling,
        "optimize": True,
        "progressive": True,
    }
    if icc_profile:
        save_kwargs["icc_profile"] = icc_profile
    rgb_img.save(buf, **save_kwargs)
    return buf.getvalue()


def _encode_high_sharpness_jpeg(
    rgb_img: Image.Image,
    target_quality: int,
    apply_size_cap: bool,
    icc_profile: Optional[bytes] = None,
) -> bytes:
    """
    Codifica en JPEG priorizando nitidez de etiquetas (4:4:4, o 4:2:2 si supera 500 KB)
    sin caer en 4:2:0 agresivo cuando la calidad configurada es >= 82 %.
    """
    if target_quality < MIN_ITERATIVE_JPEG_QUALITY:
        return _encode_jpeg(rgb_img, quality=target_quality, subsampling=2, icc_profile=icc_profile)

    best_bytes = _encode_jpeg(rgb_img, quality=target_quality, subsampling=0, icc_profile=icc_profile)
    if not apply_size_cap or len(best_bytes) <= TARGET_MAX_JPEG_BYTES:
        return best_bytes

    # Ajuste iterativo suave manteniendo 4:4:4 hasta el mínimo de 82 %
    q = target_quality - 2
    while q >= MIN_ITERATIVE_JPEG_QUALITY:
        candidate = _encode_jpeg(rgb_img, quality=q, subsampling=0, icc_profile=icc_profile)
        best_bytes = candidate
        if len(candidate) <= TARGET_MAX_JPEG_BYTES:
            return candidate
        q -= 2

    # Si con 4:4:4 aún supera 500 KB, probar 4:2:2 (subsampling=1) conservando >= 82 %
    for q_422 in (min(target_quality, 86), 84, MIN_ITERATIVE_JPEG_QUALITY):
        candidate = _encode_jpeg(rgb_img, quality=q_422, subsampling=1, icc_profile=icc_profile)
        best_bytes = candidate
        if len(candidate) <= TARGET_MAX_JPEG_BYTES:
            return candidate

    return best_bytes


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

            # Capturar perfil ICC original (Display P3 / Adobe RGB) ANTES de exif_transpose
            raw_icc = img.info.get("icc_profile")

            # Fuerza decodificación completa de píxeles (detecta archivos truncados o maliciosos)
            img.load()

            # Aplica orientación EXIF antes de borrar los metadatos
            transposed = ImageOps.exif_transpose(img)
            # Convierte los colores a sRGB real para no perder viveza al descartar perfiles wide-gamut
            transposed = _convert_to_srgb(transposed, raw_icc)
            out_icc = _SRGB_PROFILE_BYTES or raw_icc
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
                clean_bytes = _encode_high_sharpness_jpeg(
                    rgb_img,
                    target_quality=quality,
                    apply_size_cap=opt.enabled,
                    icc_profile=out_icc,
                )
                mime_type, ext = "image/jpeg", "jpg"

            elif target_format == "WEBP":
                output = io.BytesIO()
                clean_img = (
                    transposed.convert("RGBA")
                    if _has_transparency(transposed)
                    else transposed.convert("RGB")
                )
                webp_kwargs: dict = {"format": "WEBP", "quality": quality, "method": 4}
                if out_icc:
                    webp_kwargs["icc_profile"] = out_icc
                clean_img.save(output, **webp_kwargs)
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
