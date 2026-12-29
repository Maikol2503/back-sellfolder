from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from typing import Any, Callable, Optional, Protocol, Type, TypeVar

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

E = TypeVar("E", bound="DomainEvent")


# ---------------------------------------------------------------------------
# Eventos de dominio tipados (sin acoplamiento a FastAPI ni JSON en BD)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DomainEvent:
    tenant_id: str
    actor_user_id: Optional[str] = None
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class ProductMarkedSold(DomainEvent):
    product_id: str = ""
    product_code: Optional[str] = None
    product_name: Optional[str] = None
    actor_name: str = ""


@dataclass(frozen=True)
class ProductDeleted(DomainEvent):
    product_id: str = ""
    product_code: Optional[str] = None
    product_name: Optional[str] = None
    actor_name: str = ""


@dataclass(frozen=True)
class SaleRegistered(DomainEvent):
    sale_id: str = ""
    sale_code: Optional[str] = None
    product_id: Optional[str] = None
    folder_id: Optional[str] = None
    is_external_product: bool = False
    seller_user_id: Optional[str] = None
    actor_name: str = ""


@dataclass(frozen=True)
class ShipmentPacked(DomainEvent):
    shipment_id: str = ""
    sale_id: str = ""
    sale_code: Optional[str] = None
    actor_name: str = ""


@dataclass(frozen=True)
class ShipmentShipped(DomainEvent):
    shipment_id: str = ""
    sale_id: str = ""
    sale_code: Optional[str] = None
    tracking_number: Optional[str] = None
    actor_name: str = ""


# ---------------------------------------------------------------------------
# Interfaz desacoplada de cola de tareas (lista para evolucionar a Redis / ARQ)
# ---------------------------------------------------------------------------


class TaskQueueProtocol(Protocol):
    """Contrato común para encolar trabajos fuera del ciclo síncrono HTTP."""

    def enqueue(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None: ...


class FastAPIBackgroundTaskQueue:
    """Adaptador sobre FastAPI BackgroundTasks (ejecución aislada tras enviar la respuesta HTTP)."""

    def __init__(self, background_tasks: BackgroundTasks) -> None:
        self._background_tasks = background_tasks

    def enqueue(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        self._background_tasks.add_task(func, *args, **kwargs)


class InlineTaskQueue:
    """Fallback síncrono para entornos sin request HTTP (CLI, scripts o llamadas internas)."""

    def enqueue(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        try:
            func(*args, **kwargs)
        except Exception as exc:
            logger.exception("Error ejecutando tarea inline %s: %s", getattr(func, "__name__", func), exc)


def resolve_task_queue(
    background_tasks: Optional[BackgroundTasks] = None,
    task_queue: Optional[TaskQueueProtocol] = None,
) -> TaskQueueProtocol:
    if task_queue is not None:
        return task_queue
    if background_tasks is not None:
        return FastAPIBackgroundTaskQueue(background_tasks)
    return InlineTaskQueue()


def build_isolated_session_factory(db: Session) -> Callable[[], Session]:
    """
    Construye una fábrica de sesiones SQLAlchemy ligada al mismo Engine/bind que la petición,
    para que cada tarea en segundo plano abra y cierre su propia sesión aislada (compatible con
    TiDB/MySQL en producción y SQLite en memoria en pytest).
    """
    bind = db.get_bind()
    factory = sessionmaker(
        bind=bind,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    return factory


# ---------------------------------------------------------------------------
# Bus de Eventos Interno (pub/sub en proceso con despacho vía TaskQueueProtocol)
# ---------------------------------------------------------------------------


class DomainEventBus:
    def __init__(self) -> None:
        self._subscribers: dict[Type[DomainEvent], list[Callable[..., Any]]] = {}

    def subscribe(
        self,
        event_type: Type[E],
        handler: Callable[[E], Any],
    ) -> None:
        handlers = self._subscribers.setdefault(event_type, [])
        if handler not in handlers:
            handlers.append(handler)

    def clear_subscribers(self) -> None:
        self._subscribers.clear()

    def publish(
        self,
        event: DomainEvent,
        *,
        background_tasks: Optional[BackgroundTasks] = None,
        task_queue: Optional[TaskQueueProtocol] = None,
    ) -> int:
        """
        Despacha el evento a todos los suscriptores registrados encolándolos en `task_queue`
        para no bloquear el ciclo HTTP síncrono.
        """
        handlers = list(self._subscribers.get(type(event), ()))
        if not handlers:
            return 0
        queue = resolve_task_queue(background_tasks=background_tasks, task_queue=task_queue)
        for handler in handlers:
            queue.enqueue(self._safe_invoke, handler, event)
        return len(handlers)

    @staticmethod
    def _safe_invoke(handler: Callable[[DomainEvent], Any], event: DomainEvent) -> None:
        try:
            handler(event)
        except Exception as exc:
            logger.exception(
                "Error en handler '%s' para evento %s: %s",
                getattr(handler, "__name__", handler),
                type(event).__name__,
                exc,
            )


event_bus = DomainEventBus()


# ---------------------------------------------------------------------------
# Jobs aislados en segundo plano (Web Push, miniaturas Base64, R2 y emails)
# ---------------------------------------------------------------------------


def run_notification_post_effects_job(
    *,
    session_factory: Callable[[], Session],
    tenant_id: str,
    thumbnail_tasks: list[tuple[str, str]],
    push_tasks: list[dict[str, Any]],
    storage_keys_to_delete: Optional[list[str]] = None,
    storage_delete_fn: Optional[Callable[[str], None]] = None,
) -> None:
    """
    Ejecuta fuera del ciclo HTTP síncrono:
    1. Generación de miniaturas Base64 y actualización en `notifications.thumbnail_data_url`.
    2. Envío Web Push (`pywebpush`) a los dispositivos suscritos.
    3. Purga opcional de archivos en R2/disco (siempre DESPUÉS de generar miniaturas).
    """
    from app.models.notification import Notification
    from app.services.notification_service import NotificationService, _build_thumbnail_data_url

    db = session_factory()
    try:
        # 1. Miniaturas Base64 desde R2/disco (con caché por storage_key en el mismo lote)
        if thumbnail_tasks:
            thumb_cache: dict[str, Optional[str]] = {}
            updated_any = False
            for notif_id, storage_key in thumbnail_tasks:
                if storage_key not in thumb_cache:
                    thumb_cache[storage_key] = _build_thumbnail_data_url(storage_key)
                data_url = thumb_cache[storage_key]
                if data_url:
                    notif = db.get(Notification, notif_id)
                    if notif is not None and notif.tenant_id == tenant_id:
                        notif.thumbnail_data_url = data_url
                        updated_any = True
            if updated_any:
                db.commit()

        # 2. Envíos Web Push (pywebpush) sin bloquear el request HTTP
        if push_tasks:
            notif_svc = NotificationService(db)
            for push_item in push_tasks:
                notif_svc._send_web_push(
                    tenant_id=tenant_id,
                    user_id=push_item["user_id"],
                    title=push_item["title"],
                    body=push_item["body"],
                    url=push_item.get("url", "/notifications"),
                    tag=push_item.get("tag"),
                )
            db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Error en post-efectos de notificación (tenant=%s): %s", tenant_id, exc)
    finally:
        db.close()

    # 3. Borrado físico en R2/disco después de haber generado las miniaturas
    if storage_keys_to_delete:
        run_delete_storage_keys_job(
            tenant_id=tenant_id,
            storage_keys=storage_keys_to_delete,
            delete_fn=storage_delete_fn,
        )


def run_delete_storage_keys_job(
    *,
    tenant_id: str,
    storage_keys: list[str],
    delete_fn: Optional[Callable[[str], None]] = None,
) -> None:
    """Purga en segundo plano objetos privados de Cloudflare R2 / disco tras confirmar la BD."""
    from app.services import storage_service
    from app.services.storage_service import verify_key_belongs_to_tenant

    remover = delete_fn or storage_service.storage_backend.delete_file
    for key in set(storage_keys):
        if not key:
            continue
        try:
            verify_key_belongs_to_tenant(key, tenant_id)
            remover(key)
        except Exception as exc:
            logger.warning("Error purgando objeto '%s' en segundo plano: %s", key, exc)
