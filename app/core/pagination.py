import base64
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import HTTPException, status
from sqlalchemy import and_, or_


def encode_keyset_cursor(ts: datetime, row_id: str) -> str:
    """Codifica un cursor opaco URL-safe a partir de `(timestamp, id)` para keyset pagination."""
    if ts.tzinfo is None:
        normalized = ts.replace(tzinfo=timezone.utc)
    else:
        normalized = ts.astimezone(timezone.utc)
    raw = f"{normalized.isoformat()}|{row_id}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_keyset_cursor(cursor: str) -> tuple[datetime, str]:
    """Decodifica un cursor opaco o devuelve HTTP 400 si es inválido."""
    try:
        cleaned = cursor.strip()
        padding = "=" * (-len(cleaned) % 4)
        decoded = base64.urlsafe_b64decode(cleaned + padding).decode("utf-8")
        ts_str, row_id = decoded.split("|", 1)
        if not row_id:
            raise ValueError("empty row_id")
        parsed_ts = datetime.fromisoformat(ts_str)
        if parsed_ts.tzinfo is None:
            parsed_ts = parsed_ts.replace(tzinfo=timezone.utc)
        return parsed_ts, row_id
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cursor de paginación inválido.",
        ) from exc


def keyset_predicate(
    ts_col,
    id_col,
    cursor_ts: datetime,
    cursor_id: str,
    *,
    direction: Literal["desc", "asc"] = "desc",
    naive_ts: bool = False,
):
    """
    Construye el predicado SQL index-friendly para paginación por cursor:
    - direction='desc': `(ts < cursor_ts) OR (ts = cursor_ts AND id < cursor_id)`
    - direction='asc':  `(ts > cursor_ts) OR (ts = cursor_ts AND id > cursor_id)`
    """
    cmp_ts = cursor_ts.replace(tzinfo=None) if naive_ts else cursor_ts
    if direction == "asc":
        return or_(
            ts_col > cmp_ts,
            and_(ts_col == cmp_ts, id_col > cursor_id),
        )
    return or_(
        ts_col < cmp_ts,
        and_(ts_col == cmp_ts, id_col < cursor_id),
    )


def encode_ranked_keyset_cursor(rank: int, ts: datetime, row_id: str) -> str:
    """Codifica un cursor opaco URL-safe para `(rank ASC, timestamp DESC, id DESC)`."""
    if ts.tzinfo is None:
        normalized = ts.replace(tzinfo=timezone.utc)
    else:
        normalized = ts.astimezone(timezone.utc)
    raw = f"{rank}|{normalized.isoformat()}|{row_id}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_ranked_keyset_cursor(cursor: str) -> tuple[int, datetime, str]:
    """Decodifica un cursor con prioridad `(rank, ts, id)` (compatible con formato legacy `ts|id`)."""
    try:
        cleaned = cursor.strip()
        padding = "=" * (-len(cleaned) % 4)
        decoded = base64.urlsafe_b64decode(cleaned + padding).decode("utf-8")
        parts = decoded.split("|")
        if len(parts) == 3:
            rank = int(parts[0])
            ts_str, row_id = parts[1], parts[2]
        elif len(parts) == 2:
            rank = 0
            ts_str, row_id = parts[0], parts[1]
        else:
            raise ValueError("invalid parts")
        if not row_id:
            raise ValueError("empty row_id")
        parsed_ts = datetime.fromisoformat(ts_str)
        if parsed_ts.tzinfo is None:
            parsed_ts = parsed_ts.replace(tzinfo=timezone.utc)
        return rank, parsed_ts, row_id
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cursor de paginación inválido.",
        ) from exc


def encode_taken_keyset_cursor(taken_at: datetime, created_at: datetime, row_id: str) -> str:
    """Codifica un cursor opaco URL-safe para `(taken_at DESC, created_at DESC, id DESC)`."""
    def _iso(dt: datetime) -> str:
        normalized = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        return normalized.isoformat()

    raw = f"t|{_iso(taken_at)}|{_iso(created_at)}|{row_id}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_taken_keyset_cursor(cursor: str) -> tuple[datetime, datetime, str]:
    """Decodifica un cursor de orden `(taken_at DESC, created_at DESC, id DESC)`."""
    try:
        cleaned = cursor.strip()
        padding = "=" * (-len(cleaned) % 4)
        decoded = base64.urlsafe_b64decode(cleaned + padding).decode("utf-8")
        parts = decoded.split("|")
        if len(parts) != 4 or parts[0] != "t":
            raise ValueError("invalid parts")
        taken_at = datetime.fromisoformat(parts[1])
        created_at = datetime.fromisoformat(parts[2])
        row_id = parts[3]
        if not row_id:
            raise ValueError("empty row_id")
        if taken_at.tzinfo is None:
            taken_at = taken_at.replace(tzinfo=timezone.utc)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        return taken_at, created_at, row_id
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cursor de paginación inválido.",
        ) from exc


def compute_next_cursor(
    rows: list,
    limit: int,
    *,
    ts_getter,
    id_getter,
) -> tuple[list, bool, Optional[str]]:
    """Recorta `rows` obtenidos con `limit + 1` y genera `(items, has_more, next_cursor)`."""
    has_more = len(rows) > limit
    page = rows[:limit]
    if not has_more or not page:
        return page, False, None
    last = page[-1]
    return page, True, encode_keyset_cursor(ts_getter(last), id_getter(last))
