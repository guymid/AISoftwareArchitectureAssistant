"""Record and replay LLM HTTP calls ("cassettes").

The chat model's httpx client gets a transport that looks every request up by a hash of its
method, path and canonical JSON body (model, messages, tools, sampling and template options).
So a recording is reused only for exactly the same prompt; any change to a prompt, to the
retrieved context or to a tool result is a miss, never a stale answer.

* record: call the model and save each response.
* replay: never call the model. A miss raises `CassetteMiss`, which names the role and the
  start of the last message, so a CI failure says what changed.
* auto: replay when recorded, otherwise call and record (a response cache for eval runs).

Only the response is stored, with a short preview of the request for humans: no headers, so the
API key never reaches a cassette. Streaming responses are buffered whole, which is fine for evals
and CI but not for an interactive UI.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

import httpx


class CassetteMiss(RuntimeError):
    """Replay mode found no recording for a request."""


def request_key(method: str, path: str, body: bytes) -> str:
    try:
        canon = json.dumps(json.loads(body or b"{}"), sort_keys=True, ensure_ascii=False)
    except ValueError:
        canon = body.decode("utf-8", "replace")
    return hashlib.sha256(f"{method} {path}\n{canon}".encode()).hexdigest()


def _preview(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return {}
    msgs = data.get("messages") or []
    last = msgs[-1].get("content") if msgs and isinstance(msgs[-1], dict) else ""
    if isinstance(last, list):
        last = " ".join(str(p.get("text", "")) for p in last if isinstance(p, dict))
    return {
        "model": data.get("model"),
        "messages": len(msgs),
        "tools": len(data.get("tools") or []),
        "stream": bool(data.get("stream")),
        "last_message": str(last or "")[:300],
    }


class Cassette:
    def __init__(self, directory: Path, mode: str) -> None:
        if mode not in ("record", "replay", "auto"):
            raise ValueError(f"cassette mode must be record, replay or auto, not {mode!r}")
        self.dir = directory
        self.mode = mode
        self.hits = 0
        self.recorded = 0
        self._lock = threading.Lock()

    def _path(self, key: str) -> Path:
        return self.dir / key[:2] / f"{key}.json"

    def lookup(self, request: httpx.Request) -> tuple[str, httpx.Response | None]:
        body = request.content
        key = request_key(request.method, request.url.path, body)
        p = self._path(key)
        if self.mode != "record" and p.exists():
            rec = json.loads(p.read_text(encoding="utf-8"))
            with self._lock:
                self.hits += 1
            resp = httpx.Response(
                rec["status"],
                headers={"content-type": rec["content_type"]},
                content=rec["body"].encode("utf-8"),
                request=request,
            )
            return key, resp
        if self.mode == "replay":
            pv = _preview(body)
            raise CassetteMiss(
                f"no recorded LLM response for this request (key {key[:12]}, {pv.get('messages')} "
                f"messages, last: {pv.get('last_message', '')[:160]!r}). The prompt or its context "
                "changed: re-record with the local model (see evals/run_gate.py --record)."
            )
        return key, None

    def save(self, key: str, request: httpx.Request, status: int, content_type: str, body: bytes) -> None:
        if status >= 400:
            return  # never record errors
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "key": key,
            "request": _preview(request.content),
            "status": status,
            "content_type": content_type,
            "body": body.decode("utf-8", "replace"),
        }
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
        with self._lock:
            self.recorded += 1


class CassetteTransport(httpx.BaseTransport):
    def __init__(self, cassette: Cassette, inner: httpx.BaseTransport | None = None) -> None:
        self.cassette = cassette
        self.inner = inner or httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.read()
        key, hit = self.cassette.lookup(request)
        if hit is not None:
            return hit
        resp = self.inner.handle_request(request)
        body = resp.read()
        resp.close()
        ctype = resp.headers.get("content-type", "application/json")
        self.cassette.save(key, request, resp.status_code, ctype, body)
        return httpx.Response(
            resp.status_code, headers={"content-type": ctype}, content=body, request=request
        )

    def close(self) -> None:
        self.inner.close()


class AsyncCassetteTransport(httpx.AsyncBaseTransport):
    def __init__(self, cassette: Cassette, inner: httpx.AsyncBaseTransport | None = None) -> None:
        self.cassette = cassette
        self.inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        key, hit = self.cassette.lookup(request)
        if hit is not None:
            return hit
        resp = await self.inner.handle_async_request(request)
        body = await resp.aread()
        await resp.aclose()
        ctype = resp.headers.get("content-type", "application/json")
        self.cassette.save(key, request, resp.status_code, ctype, body)
        return httpx.Response(
            resp.status_code, headers={"content-type": ctype}, content=body, request=request
        )

    async def aclose(self) -> None:
        await self.inner.aclose()


_cassettes: dict[tuple[str, str], Cassette] = {}
_lock = threading.Lock()


def get_cassette(directory: Path, mode: str) -> Cassette:
    """One shared cassette per (directory, mode), so its hit and record counters are global."""
    k = (str(directory.resolve()), mode)
    with _lock:
        if k not in _cassettes:
            _cassettes[k] = Cassette(directory, mode)
        return _cassettes[k]


def http_clients(directory: Path, mode: str, timeout: float) -> tuple[httpx.Client, httpx.AsyncClient]:
    c = get_cassette(directory, mode)
    return (
        httpx.Client(transport=CassetteTransport(c), timeout=timeout),
        httpx.AsyncClient(transport=AsyncCassetteTransport(c), timeout=timeout),
    )
