from collections import deque
import threading
import time
from typing import Callable

from fastapi import HTTPException, Request, status


class SlidingWindowRateLimiter:
    """Limitador de peticiones en memoria por IP + ruta para frenar ataques de fuerza bruta."""

    def __init__(self, max_keys: int = 10000) -> None:
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def check(self, key: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds

        with self._lock:
            # Limpieza defensiva si crece demasiado la tabla en memoria
            if key not in self._buckets and len(self._buckets) >= self._max_keys:
                stale_keys = [
                    k for k, timestamps in self._buckets.items()
                    if not timestamps or timestamps[-1] <= cutoff
                ]
                for stale_key in stale_keys:
                    self._buckets.pop(stale_key, None)

            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                retry_after = max(1, int(window_seconds - (now - bucket[0])))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Demasiados intentos seguidos. Espera un momento antes de reintentar.",
                    headers={"Retry-After": str(retry_after)},
                )

            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()


def get_client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit(limit: int, window_seconds: int = 60, scope: str = "default") -> Callable[[Request], None]:
    """Dependencia reutilizable para proteger endpoints sensibles (login, registro, etc.)."""

    def _dependency(request: Request) -> None:
        client_ip = get_client_ip(request)
        key = f"{scope}:{client_ip}"
        rate_limiter.check(key=key, limit=limit, window_seconds=window_seconds)

    return _dependency
