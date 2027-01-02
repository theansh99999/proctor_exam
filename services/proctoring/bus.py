"""
services/proctoring/bus.py
--------------------------
Publish/subscribe for live proctoring events.

Why this exists: the old connection manager kept teacher WebSockets in a plain
in-process dict, so with two application instances a teacher only saw the
students that happened to land on the same instance. Every live event now goes
through this bus. With the in-process backend the behaviour is identical to
before; with Redis pub/sub every instance delivers every event to its own
sockets, which is what makes the service safe to run more than once.

Design notes:
- publish() always dispatches to local subscribers first, so an embedded
  deployment behaves deterministically and does not depend on a broker being up.
- Redis delivery is best effort: a broker outage degrades to local-only
  delivery and is logged, it never fails the ingest request.
- Messages carry an origin instance id so an instance ignores its own echo from
  the broker.
"""
import asyncio
import json
import logging
import os
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional

from services.proctoring import config

logger = logging.getLogger("examproctor.proctoring.bus")

Handler = Callable[[Dict[str, Any]], Awaitable[None]]


class EventBus:
    """Minimal pub/sub interface shared by the in-process and Redis backends."""

    backend = "abstract"

    def __init__(self) -> None:
        self._handlers: List[Handler] = []
        self.instance_id = uuid.uuid4().hex

    # ── Subscription ─────────────────────────────────────────────────────────
    def subscribe(self, handler: Handler) -> None:
        if handler not in self._handlers:
            self._handlers.append(handler)

    async def _dispatch_local(self, message: Dict[str, Any]) -> None:
        for handler in list(self._handlers):
            try:
                await handler(message)
            except Exception as exc:  # a bad subscriber must not break ingest
                logger.warning("[PROCTORING_BUS] Subscriber failed: %s", exc)

    # ── Lifecycle ────────────────────────────────────────────────────────────
    async def start(self) -> None:
        """Start background delivery. No-op for the in-process bus."""
        return None

    async def publish(self, message: Dict[str, Any]) -> None:
        await self._dispatch_local(message)

    async def close(self) -> None:
        self._handlers.clear()

    def health(self) -> Dict[str, Any]:
        return {"backend": self.backend, "subscribers": len(self._handlers)}


class InMemoryEventBus(EventBus):
    """Delivers to subscribers inside this process only."""

    backend = config.BUS_MEMORY


class RedisEventBus(EventBus):
    """Delivers to every process subscribed to the channel."""

    backend = config.BUS_REDIS

    def __init__(self, redis_url: str, channel: str) -> None:
        super().__init__()
        self.redis_url = redis_url
        self.channel = channel
        self._client = None
        self._pubsub = None
        self._listener_task: Optional[asyncio.Task] = None
        self._remote_failures = 0

    def _client_or_none(self):
        if self._client is not None:
            return self._client
        try:
            from redis import asyncio as aioredis  # redis>=4.2
        except ImportError:  # pragma: no cover - depends on installed redis
            logger.warning("[PROCTORING_BUS] redis asyncio client unavailable; local delivery only.")
            return None
        try:
            self._client = aioredis.from_url(
                self.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=2.0,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("[PROCTORING_BUS] Could not create Redis client: %s", exc)
            return None
        return self._client

    async def start(self) -> None:
        if self._listener_task is not None and not self._listener_task.done():
            return
        client = self._client_or_none()
        if client is None:
            return
        try:
            self._pubsub = client.pubsub()
            await self._pubsub.subscribe(self.channel)
        except Exception as exc:
            logger.warning("[PROCTORING_BUS] Redis subscribe failed (%s). Local delivery only.", exc)
            self._pubsub = None
            return
        self._listener_task = asyncio.create_task(self._listen())

    async def _listen(self) -> None:
        try:
            async for message in self._pubsub.listen():
                if message.get("type") != "message":
                    continue
                payload = message.get("data")
                try:
                    decoded = json.loads(payload) if isinstance(payload, str) else payload
                except (TypeError, ValueError):
                    continue
                if not isinstance(decoded, dict):
                    continue
                if decoded.get("origin") == self.instance_id:
                    continue  # already dispatched locally by publish()
                await self._dispatch_local(decoded)
        except asyncio.CancelledError:  # pragma: no cover - shutdown path
            raise
        except Exception as exc:  # pragma: no cover - broker dropped
            logger.warning("[PROCTORING_BUS] Redis listener stopped: %s", exc)

    async def publish(self, message: Dict[str, Any]) -> None:
        await self._dispatch_local(message)
        client = self._client_or_none()
        if client is None:
            return
        envelope = dict(message)
        envelope["origin"] = self.instance_id
        try:
            await client.publish(self.channel, json.dumps(envelope, default=str))
            self._remote_failures = 0
        except Exception as exc:
            self._remote_failures += 1
            if self._remote_failures in (1, 10, 100):
                logger.warning("[PROCTORING_BUS] Redis publish failed (%s). Local delivery only.", exc)

    async def close(self) -> None:
        if self._listener_task is not None:
            self._listener_task.cancel()
            self._listener_task = None
        if self._pubsub is not None:
            try:
                await self._pubsub.close()
            except Exception:
                pass
            self._pubsub = None
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
        await super().close()

    def health(self) -> Dict[str, Any]:
        base = super().health()
        base["channel"] = self.channel
        base["listener"] = bool(self._listener_task and not self._listener_task.done())
        return base


_bus: Optional[EventBus] = None


def _redis_reachable(redis_url: str) -> bool:
    """Short blocking check so 'auto' never silently loses cross-instance delivery."""
    try:
        import redis  # sync client, used only for the probe
    except ImportError:
        return False
    try:
        client = redis.Redis.from_url(redis_url, socket_connect_timeout=0.5, socket_timeout=0.5)
        client.ping()
        return True
    except Exception:
        return False


def _create_bus() -> EventBus:
    backend = config.bus_backend()
    if backend == config.BUS_REDIS:
        redis_url = (os.getenv("REDIS_URL") or "").strip()
        if redis_url and _redis_reachable(redis_url):
            logger.info("[PROCTORING_BUS] Using Redis pub/sub on channel '%s'.", config.events_channel())
            return RedisEventBus(redis_url, config.events_channel())
        logger.error(
            "[PROCTORING_BUS] Redis requested but unreachable: falling back to in-process delivery. "
            "Live monitoring will only reach candidates connected to this process. "
            "core/runtime_checks refuses this combination on a multi-instance production deploy."
        )
    elif backend == config.BUS_REDIS:
        pass
    else:
        logger.warning("[PROCTORING_BUS] Backend '%s' is in-process: live monitoring is per instance.", backend)
    return InMemoryEventBus()


def get_bus() -> EventBus:
    global _bus
    if _bus is None:
        _bus = _create_bus()
    return _bus


async def reset_bus() -> None:
    """Drop the singleton (tests and shutdown)."""
    global _bus
    if _bus is not None:
        await _bus.close()
    _bus = None
