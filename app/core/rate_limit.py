from collections import deque
import logging
import threading
import time
from typing import Any, Callable, Optional, Protocol
import uuid

from fastapi import HTTPException, Request, status

from app.core.config import settings

logger = logging.getLogger(__name__)


class RateLimiterBackend(Protocol):
    """Contrato común para rate limiting local en memoria o distribuido (Redis)."""

    def check(self, key: str, limit: int, window_seconds: int) -> None: ...

    def reset(self) -> None: ...


class SlidingWindowRateLimiter:
    """Limitador de peticiones en memoria por IP + ruta para instancia única."""

    def __init__(self, max_keys: int = 10000) -> None:
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def check(self, key: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds

        with self._lock:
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


# Script Lua atómico para ventana deslizante exacta compartida entre réplicas en Redis
_REDIS_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry_ms = window_ms
  if oldest and #oldest >= 2 then
    retry_ms = math.max(1000, window_ms - (now_ms - tonumber(oldest[2])))
  end
  return {0, math.ceil(retry_ms / 1000)}
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms + 1000)
return {1, 0}
"""


class RedisSlidingWindowRateLimiter:
    """
    Adaptador distribuido de ventana deslizante sobre Redis (listo para escalar a 2+ réplicas
    en Railway). Si Redis falla transitoriamente, degrada al fallback local en memoria sin tumbar
    la API.
    """

    def __init__(
        self,
        redis_client: Any,
        *,
        key_prefix: str = "sf:rl:",
        fallback: Optional[SlidingWindowRateLimiter] = None,
    ) -> None:
        self._redis = redis_client
        self._key_prefix = key_prefix
        self._fallback = fallback or SlidingWindowRateLimiter()

    def check(self, key: str, limit: int, window_seconds: int) -> None:
        now_ms = int(time.time() * 1000)
        window_ms = int(window_seconds * 1000)
        member = f"{now_ms}:{uuid.uuid4().hex[:8]}"
        redis_key = f"{self._key_prefix}{key}"

        try:
            res = self._redis.eval(
                _REDIS_SLIDING_WINDOW_LUA,
                1,
                redis_key,
                now_ms,
                window_ms,
                limit,
                member,
            )
            allowed = int(res[0]) == 1
            retry_after = max(1, int(res[1])) if len(res) > 1 else 1
        except Exception as exc:
            logger.warning("Redis rate limiter no disponible; usando fallback en memoria: %s", exc)
            self._fallback.check(key=key, limit=limit, window_seconds=window_seconds)
            return

        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Demasiados intentos seguidos. Espera un momento antes de reintentar.",
                headers={"Retry-After": str(retry_after)},
            )

    def reset(self) -> None:
        self._fallback.reset()
        try:
            scan_iter = getattr(self._redis, "scan_iter", None)
            if callable(scan_iter):
                keys = list(scan_iter(match=f"{self._key_prefix}*"))
                if keys:
                    self._redis.delete(*keys)
        except Exception:
            pass


def build_rate_limiter() -> RateLimiterBackend:
    """Construye el adaptador de rate limiting según configuración (`memory` o `redis`)."""
    if settings.RATE_LIMIT_BACKEND == "redis" and settings.REDIS_URL:
        try:
            import redis  # type: ignore[import-not-found]

            client = redis.Redis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
            return RedisSlidingWindowRateLimiter(client)
        except Exception as exc:
            logger.warning(
                "No se pudo inicializar Redis para rate_limit (%s); iniciando en modo memoria.",
                exc,
            )
    return SlidingWindowRateLimiter()


rate_limiter: RateLimiterBackend = build_rate_limiter()


def get_client_ip(request: Request) -> str:
    if settings.TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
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
