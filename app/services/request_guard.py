"""Duplicate-request protection for /api/chat.

* A client that retries after a 502/503/504 or a dropped connection sends the same
  ``X-Client-Request-Id``. If the first attempt already finished, its stored answer is
  returned (no second AI call, no duplicate message); if it is still running, the retry
  waits for it instead of starting a second one.
* Not done, by measurement: stopping the server when the client disconnects. Cancelling
  the middleware task does not stop the route (tested on a real server: the abandoned
  question still got its answer stored), and a provider call already running in a worker
  thread cannot be interrupted. The cost of an abandoned question is bounded by the
  gateway's 50 s budget.
State is per process (an in-memory table, 5-minute TTL): enough for one instance, and it
degrades safely to the previous behaviour with several instances.
"""
import asyncio
import time

from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

CHAT_PATH = "/api/chat"
HEADER = "x-client-request-id"
TTL_SECONDS = 300
MAX_ENTRIES = 500
_done: dict = {}       # key -> (stored_at, status, body, media_type)
_running: dict = {}    # key -> asyncio.Future that resolves to the stored tuple


def _prune(now: float) -> None:
    for key in [k for k, v in _done.items() if now - v[0] > TTL_SECONDS]:
        _done.pop(key, None)
    while len(_done) > MAX_ENTRIES:
        _done.pop(next(iter(_done)), None)


def _replay(entry) -> Response:
    _, status, body, media = entry
    return Response(content=body, status_code=status, media_type=media, headers={"X-Nabil-Replayed": "1"})


class ChatRequestGuard(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        request_id = request.headers.get(HEADER, "").strip()[:80]
        if request.method != "POST" or request.url.path != CHAT_PATH or not request_id:
            return await call_next(request)

        key = request_id
        now = time.monotonic()
        _prune(now)
        if key in _done:
            return _replay(_done[key])
        if key in _running:
            try:
                return _replay(await asyncio.wait_for(asyncio.shield(_running[key]), timeout=95))
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                return JSONResponse({"detail": "الأستاذ نبيل ما زال يحضّر الجواب. أعد المحاولة بعد قليل."}, status_code=503)

        future = asyncio.get_running_loop().create_future()
        _running[key] = future
        try:
            response = await call_next(request)
            body = b"".join([chunk async for chunk in response.body_iterator])
            entry = (time.monotonic(), response.status_code, body, response.media_type or "application/json")
            if response.status_code == 200:  # failures stay retryable
                _done[key] = entry
            if not future.done():
                future.set_result(entry)
            return Response(content=body, status_code=response.status_code, media_type=entry[3],
                            headers={k: v for k, v in response.headers.items()
                                     if k.lower() not in ("content-length", "content-type")})
        except BaseException:
            if not future.done():
                future.set_exception(RuntimeError("cancelled"))
                future.exception()  # mark retrieved
            raise
        finally:
            _running.pop(key, None)
