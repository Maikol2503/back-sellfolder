import asyncio
from datetime import datetime, timezone
import json
import threading
from typing import Any, AsyncGenerator, Optional


class FulfillmentStreamBroker:
    """
    Broker SSE ligero por tienda para refrescar en vivo la cola del empaquetador
    sin polling agresivo. Aislado estrictamente por `tenant_id`.
    """

    def __init__(self, max_queue_size: int = 32) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]]] = {}
        self._max_queue_size = max_queue_size

    def subscribe(
        self,
        tenant_id: str,
    ) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        entry = (loop, queue)
        with self._lock:
            self._subscribers.setdefault(tenant_id, set()).add(entry)
        return entry

    def unsubscribe(
        self,
        tenant_id: str,
        entry: tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]],
    ) -> None:
        with self._lock:
            subs = self._subscribers.get(tenant_id)
            if subs:
                subs.discard(entry)
                if not subs:
                    self._subscribers.pop(tenant_id, None)

    def notify(
        self,
        tenant_id: str,
        reason: str,
        *,
        sale_id: Optional[str] = None,
        shipment_id: Optional[str] = None,
    ) -> int:
        payload: dict[str, Any] = {
            "reason": reason,
            "sale_id": sale_id,
            "shipment_id": shipment_id,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            targets = list(self._subscribers.get(tenant_id, ()))
        delivered = 0
        for loop, queue in targets:
            if loop.is_closed():
                continue

            def _push(q: asyncio.Queue[dict[str, Any]] = queue, data: dict[str, Any] = payload) -> None:
                try:
                    if q.full():
                        q.get_nowait()
                    q.put_nowait(data)
                except Exception:
                    pass

            try:
                loop.call_soon_threadsafe(_push)
                delivered += 1
            except RuntimeError:
                pass
        return delivered

    async def event_generator(
        self,
        tenant_id: str,
        *,
        heartbeat_seconds: float = 25.0,
        max_events: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        entry = self.subscribe(tenant_id)
        _, queue = entry
        sent = 0
        try:
            init_payload = json.dumps(
                {"tenant_id": tenant_id, "at": datetime.now(timezone.utc).isoformat()}
            )
            yield f"event: connected\ndata: {init_payload}\n\n"
            sent += 1
            if max_events is not None and sent >= max_events:
                return

            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                    yield f"event: queue_updated\ndata: {json.dumps(item)}\n\n"
                    sent += 1
                    if max_events is not None and sent >= max_events:
                        return
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    if max_events is not None and sent >= max_events:
                        return
        finally:
            self.unsubscribe(tenant_id, entry)


fulfillment_stream_broker = FulfillmentStreamBroker()
