import asyncio
from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.core.config import settings
from app.services.retention_service import (
    RETENTION_SWEEP_INTERVAL_SECONDS,
    run_retention_sweep_with_new_session,
)

logger = logging.getLogger("sellfolder")

# En producción ocultamos /docs y /openapi.json para no exponer el mapa de endpoints
is_prod = settings.ENVIRONMENT == "production"


async def _retention_background_loop() -> None:
    """Ejecuta limpieza automática de papelera (>30 días) y fotos de ventas (>90 días) cada 6 horas."""
    try:
        await asyncio.sleep(45)
        while True:
            try:
                await asyncio.to_thread(run_retention_sweep_with_new_session)
            except Exception:
                logger.exception("Error ejecutando barrido automático de retención")
            await asyncio.sleep(RETENTION_SWEEP_INTERVAL_SECONDS)
    except asyncio.CancelledError:
        return


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    task = None
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        task = asyncio.create_task(_retention_background_loop())
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    docs_url=None if is_prod else "/docs",
    redoc_url=None if is_prod else "/redoc",
    openapi_url=None if is_prod else "/openapi.json",
    lifespan=_lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


class SecurityHeadersMiddleware:
    """Middleware ASGI puro para cabeceras de seguridad (no bloquea ni bufera SSE/StreamingResponse)."""

    _HEADERS = (
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"strict-origin-when-cross-origin"),
        (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
    )

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {k.lower() for k, _ in headers}
                for key, val in self._HEADERS:
                    if key not in existing:
                        headers.append((key, val))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(SecurityHeadersMiddleware)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Impide que fallos inesperados filtren rutas del servidor, consultas SQL o trazas internas."""
    logger.exception("Unhandled server error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Error interno del servidor."},
    )


app.include_router(api_router, prefix=settings.API_PREFIX)


@app.get("/health", tags=["health"])
def root_health():
    return {"status": "ok"}
