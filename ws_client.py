"""WebSocket client pool for Sonar Radar.

Why this exists
--------------
The original project opened a new WebSocket connection per request. That is
slow and (more importantly) unstable behind NAT/CGNAT/firewalls, because idle
connections and repeated handshakes often fail.

This module provides a *persistent* connection pool per (ip, port, token).
Connections are kept open, protected by a per-connection lock (single in-flight
request per connection), and automatically reconnected on failure.

It is designed for the agent protocol used by `monitor_agent.py`:
  - first message: token (string)
  - next messages: JSON payloads
  - each payload -> one JSON response

The pool is safe to share across the whole bot.
"""

from __future__ import annotations

import atexit
import asyncio
import json
import logging
import os
import ssl
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple


logger = logging.getLogger(__name__)


try:
    import websockets
    from websockets.exceptions import ConnectionClosed
    try:
        # websockets >=14 renamed InvalidStatusCode to InvalidStatus.
        from websockets.exceptions import InvalidStatus as InvalidStatusCode
    except ImportError:  # websockets 13 compatibility without importing the deprecated alias on newer releases
        from websockets.exceptions import InvalidStatusCode
except Exception:  # pragma: no cover
    websockets = None
    ConnectionClosed = Exception
    InvalidStatusCode = Exception


Key = Tuple[str, int, str, str]


@dataclass
class _Conn:
    ws: Any
    key: Key
    created_at: float
    last_used_at: float
    lock: asyncio.Lock
    disposed: bool = False
    generation: int = 0

    @property
    def is_open(self) -> bool:
        """🔧 نسخه ۴.۲ — باگ مهم نسخه ۴.۱.

        قبلاً این‌طور بود:  `not getattr(self.ws, "closed", False)`
        در websockets >= 14 آبجکت کانکشن دیگر صفت `closed` ندارد، پس
        getattr همیشه False برمی‌گرداند و **هر سوکت مرده‌ای «باز» تشخیص
        داده می‌شد**؛ دوباره به استخر برمی‌گشت و درخواست بعدی تا تایم‌اوت
        روی آن منتظر می‌ماند. این یکی از دلایل «هنگ کردن» ربات بود.
        """
        if self.ws is None:
            return False
        try:
            state = getattr(self.ws, "state", None)
            if state is not None:
                return str(getattr(state, "name", state)).upper() == "OPEN"
            # سازگاری با نسخه‌های قدیمی (legacy API)
            if hasattr(self.ws, "closed"):
                return not bool(self.ws.closed)
            return getattr(self.ws, "close_code", None) is None
        except Exception:
            return False


class WebSocketPool:
    """A small connection pool per (ip, port, token).

    Notes:
    - Each underlying websocket connection is used sequentially (send->recv)
      because the agent protocol is request/response without request_id.
    - Concurrency is achieved by having multiple connections per host.
    """

    def __init__(
        self,
        *,
        max_per_key: int = 3,
        open_timeout: float = 6.0,
        close_timeout: float = 6.0,
        ping_interval: float = 20.0,
        ping_timeout: float = 20.0,
        max_size: Optional[int] = 4194304,
        acquire_timeout: float = 30.0,
    ) -> None:
        self.max_per_key = max(1, int(max_per_key))
        self.open_timeout = float(open_timeout)
        self.close_timeout = float(close_timeout)
        self.ping_interval = float(ping_interval)
        self.ping_timeout = float(ping_timeout)
        self.max_size = min(int(max_size or 4194304), 4194304)
        self.acquire_timeout = float(acquire_timeout)

        self._queues: Dict[Key, asyncio.LifoQueue[_Conn]] = {}
        self._counts: Dict[Key, int] = {}
        # Track both idle and checked-out sockets. close_all() must close every
        # connection during shutdown, not only those currently in an idle queue.
        self._all: Dict[int, _Conn] = {}
        self._closing = False
        self._generation = 0
        self._global_lock = asyncio.Lock()

        # best-effort cleanup on exit
        atexit.register(self._atexit_close)

    # ---------------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------------
    async def request(
        self,
        ip: str,
        port: int,
        token: str,
        payload: Dict[str, Any],
        *,
        timeout: float = 20.0,
        retries: int = 1,
        tls_certificate: str = "",
        measure_path: bool = False,
    ) -> Dict[str, Any]:
        """Send one request and return parsed JSON response.

        `retries` is the number of reconnect retries (in addition to the first try).
        """

        if websockets is None:
            return {"error": "websockets library is not installed"}

        key: Key = (str(ip), int(port), str(token or ""), str(tls_certificate or ""))
        last_err: Optional[str] = None

        # Improved retry: exponential backoff with small jitter (stable under load)
        for attempt in range(retries + 1):
            conn: Optional[_Conn] = None
            try:
                conn = await self._acquire(key)
                async with conn.lock:
                    conn.last_used_at = time.time()
                    # The timeout is a total request deadline. Previously only
                    # recv() was bounded, so a stalled TLS/WebSocket send could
                    # hang a worker and make the bot appear frozen indefinitely.
                    loop = asyncio.get_running_loop()
                    pong = None
                    if measure_path and hasattr(conn.ws, 'ping'):
                        try:
                            pong = await asyncio.wait_for(conn.ws.ping(), timeout=0.25)
                        except Exception:
                            # Optional telemetry must not invalidate an Agent response.
                            pass
                    started = loop.time()
                    deadline = started + max(0.01, float(timeout))
                    await asyncio.wait_for(
                        conn.ws.send(json.dumps(payload)),
                        timeout=max(0.001, deadline - loop.time())
                    )
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    raw = await asyncio.wait_for(conn.ws.recv(), timeout=remaining)
                    try:
                        elapsed = (loop.time()-started)*1000
                        result = json.loads(raw)
                        if measure_path and isinstance(result,dict):
                            # Always replace any untrusted metrics supplied by the peer.
                            timing={'response_ms':elapsed}
                            if isinstance(pong,asyncio.Future) and pong.done() and not pong.cancelled() and pong.exception() is None:
                                seconds=pong.result()
                                if type(seconds) in (int,float) and 0<=seconds<=60:
                                    timing['rtt_ms']=seconds*1000
                            result['_local_timing']=timing
                        return result if isinstance(result, dict) else {"error": "invalid_response_type"}
                    except Exception:
                        return {"error": "invalid_json", "raw": raw}
            except asyncio.CancelledError:
                if conn is not None:
                    await asyncio.shield(self._dispose(conn))
                    conn = None
                raise
            except asyncio.TimeoutError:
                last_err = "timeout"
                if conn:
                    await self._dispose(conn)
                    conn = None  # 🔧 v4.3: جلوگیری از dispose دوباره در finally
            except InvalidStatusCode as e:
                # Common misconfig: nginx / web server returns HTTP 200 instead of WS 101
                code = getattr(e, 'status_code', None) or getattr(getattr(e, 'response', None), 'status_code', None)
                last_err = f"invalid_status_code: {code}"
                if int(code or 0) == 200:
                    logger.error(
                        "WS handshake got HTTP 200 (expected 101). "
                        "This usually means the WS reverse-proxy is misconfigured (e.g. nginx), "
                        "or you're connecting to the HTTP port instead of the websocket endpoint. "
                        "Check: Upgrade/Connection headers, proxy_http_version 1.1, and the ws location. "
                        "Target: wss://%s:%s",
                        ip,
                        port,
                    )
                else:
                    logger.error("WS handshake failed with HTTP status: %s", code)
                if conn:
                    await self._dispose(conn)
                    conn = None
            except ConnectionClosed as e:
                last_err = f"connection_closed: {e}"
                if conn:
                    await self._dispose(conn)
                    conn = None
            except OSError as e:
                last_err = f"os_error: {e}"
                if conn:
                    await self._dispose(conn)
                    conn = None
            except Exception as e:
                last_err = f"ws_error: {e}"
                if conn:
                    await self._dispose(conn)
                    conn = None
            finally:
                # 🔧 v4.3: conn در شاخه‌های except روی None ست می‌شود.
                # قبلاً اگر کانکشن تایم‌اوت می‌خورد، هم در except و هم اینجا
                # dispose می‌شد و شمارنده _counts دو بار کم می‌شد؛ نتیجه این بود
                # که استخر فکر می‌کرد جا دارد و بیشتر از max_per_key کانکشن
                # به ایجنت می‌زد — یعنی دقیقاً همان سیلی که نود ایران را می‌خواباند.
                if conn is not None:
                    self._release(conn)

            # retry with exponential backoff (+ jitter)
            if attempt < retries:
                base = 0.35 * (2 ** attempt)
                # small deterministic jitter without random dependency
                jitter = (time.time() % 1.0) * 0.15
                await asyncio.sleep(min(6.0, base + jitter))

        return {"error": last_err or "unknown"}

    async def close_all(self) -> None:
        """Close all pooled connections."""
        if websockets is None:
            return
        async with self._global_lock:
            self._closing = True
            self._generation += 1
            connections = list(self._all.values())
            # Include any legacy queued sockets not yet registered in _all.
            for q in self._queues.values():
                while not q.empty():
                    try:
                        conn = q.get_nowait()
                    except Exception:
                        break
                    if conn is not None:
                        connections.append(conn)
            self._queues.clear()
            self._counts.clear()
        seen = set()
        try:
            for conn in connections:
                if id(conn) in seen:
                    continue
                seen.add(id(conn))
                await self._dispose(conn)
        finally:
            async with self._global_lock:
                self._closing = False

    # ---------------------------------------------------------------------
    # Internals
    # ---------------------------------------------------------------------
    async def _acquire(self, key: Key) -> _Conn:
        """Get an existing open connection, create a new one, or wait.

        This function enforces `max_per_key` strictly.
        """

        async with self._global_lock:
            if self._closing:
                raise ConnectionError("WebSocket pool is shutting down")
            generation = self._generation
            q = self._queues.get(key)
            if q is None:
                q = asyncio.LifoQueue()
                self._queues[key] = q
                self._counts[key] = 0

            # 1) Reuse idle connection if available
            try:
                conn = q.get_nowait()
                if conn and conn.is_open:
                    return conn
                # Closed connection in queue -> dispose (async) and continue.
                if conn:
                    asyncio.create_task(self._dispose(conn))
            except Exception:
                pass

            # 2) Create new connection if we are below max
            if self._counts.get(key, 0) < self.max_per_key:
                self._counts[key] = self._counts.get(key, 0) + 1
                create_new = True
            else:
                create_new = False

        if create_new:
            # connect outside global lock
            try:
                conn = await asyncio.wait_for(self._connect(key), timeout=self.acquire_timeout)
                conn.generation = generation
                async with self._global_lock:
                    closing = self._closing or generation != self._generation
                    if not closing:
                        self._all[id(conn)] = conn
                if closing:
                    await self._dispose(conn)
                    raise ConnectionError("WebSocket pool closed while connecting")
                return conn
            except BaseException:
                # Cancellation must release reserved connection capacity too.
                async with self._global_lock:
                    if generation != self._generation:
                        raise
                    self._counts[key] = max(0, self._counts.get(key, 1) - 1)
                    waiting = self._queues.get(key)
                    if waiting is not None and getattr(waiting, '_getters', None):
                        # Wake only active waiters; never accumulate stale sentinels.
                        waiting.put_nowait(None)
                raise

        # 3) Pool is full -> wait for a connection to be released
        conn = await asyncio.wait_for(q.get(), timeout=self.acquire_timeout)
        if conn and conn.is_open:
            return conn
        if conn:
            await self._dispose(conn)
        # retry
        return await self._acquire(key)

    def _release(self, conn: _Conn) -> None:
        # Never return a socket to a pool while it is being shut down.
        if self._closing or conn.disposed or conn.generation != self._generation or not conn.is_open:
            asyncio.create_task(self._dispose(conn))
            return

        q = self._queues.get(conn.key)
        if q is None:
            # pool was cleared; dispose
            asyncio.create_task(self._dispose(conn))
            return
        try:
            q.put_nowait(conn)
        except Exception:
            asyncio.create_task(self._dispose(conn))

    async def _dispose(self, conn: _Conn) -> None:
        """Close and decrement count."""
        if conn.disposed:
            return
        conn.disposed = True
        try:
            if conn.ws and conn.is_open:
                await conn.ws.close()
        except Exception:
            pass
        async with self._global_lock:
            self._all.pop(id(conn), None)
            if conn.generation != self._generation:
                return
            self._counts[conn.key] = max(0, self._counts.get(conn.key, 1) - 1)
            queue = self._queues.get(conn.key)
            if queue is not None and getattr(queue, '_getters', None):
                queue.put_nowait(None)  # Wake an active waiter without leaving stale sentinels.

    async def _connect(self, key: Key) -> _Conn:
        if websockets is None:
            raise RuntimeError("websockets library missing")

        ip, port, token, cert_pem = key
        if not cert_pem:
            raise PermissionError('Agent TLS certificate not enrolled; install/repair agent')
        # Per-agent trust anchor. Hostname/IP SAN still checked; do not disable verification.
        ctx = ssl.create_default_context(cadata=cert_pem)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        host = f'[{ip}]' if ':' in ip and not ip.startswith('[') else ip
        uri = f"wss://{host}:{port}"
        ws = await websockets.connect(
            uri,
            ssl=ctx,
            open_timeout=self.open_timeout,
            close_timeout=self.close_timeout,
            ping_interval=self.ping_interval,
            ping_timeout=self.ping_timeout,
            max_size=self.max_size,
        )

        # Send token once per connection.
        try:
            await ws.send(str(token))
        except BaseException:
            try:
                await ws.close()
            except Exception:
                pass
            raise

        now = time.time()
        return _Conn(ws=ws, key=key, created_at=now, last_used_at=now, lock=asyncio.Lock())

    def _atexit_close(self) -> None:
        # atexit can't await; best-effort synchronous close
        if websockets is None:
            return
        try:
            loop = asyncio.get_event_loop()
        except Exception:
            return

        if loop.is_closed():
            return

        async def _close():
            await self.close_all()

        try:
            if loop.is_running():
                # schedule and return
                loop.create_task(_close())
            else:
                loop.run_until_complete(_close())
        except Exception:
            pass


# A single shared pool for the whole application.
# Values are read from settings.py (and can be overridden via sonar_config.json / env).
try:
    from settings import (
        WS_POOL_MAX_PER_KEY,
        WS_OPEN_TIMEOUT,
        WS_CLOSE_TIMEOUT,
        WS_PING_INTERVAL,
        WS_PING_TIMEOUT,
        WS_MAX_MESSAGE_SIZE,
        WS_ACQUIRE_TIMEOUT,
    )

    GLOBAL_WS_POOL = WebSocketPool(
        max_per_key=WS_POOL_MAX_PER_KEY,
        open_timeout=WS_OPEN_TIMEOUT,
        close_timeout=WS_CLOSE_TIMEOUT,
        ping_interval=WS_PING_INTERVAL,
        ping_timeout=WS_PING_TIMEOUT,
        max_size=WS_MAX_MESSAGE_SIZE,
        acquire_timeout=WS_ACQUIRE_TIMEOUT,
    )
except Exception:
    # Fallback defaults
    GLOBAL_WS_POOL = WebSocketPool()


async def reconnect_all() -> None:
    """Force-close all pooled sockets so next request reconnects."""
    try:
        await GLOBAL_WS_POOL.close_all()
    except Exception:
        pass
