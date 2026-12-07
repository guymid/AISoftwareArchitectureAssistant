"""Run a blocking producer on its own thread and consume its events as a generator.

Starlette may resume a sync generator on different worker threads, which breaks context
variables (usage accounting, LangSmith run trees) if the work ran inside the generator. The
producer runs on one dedicated thread instead (with a copy of the caller's context) and hands
events over a bounded queue. Closing the generator (client disconnect) makes `emit` return False,
which producers treat as "stop now".
"""

from __future__ import annotations

import contextvars
import queue
import threading
from collections.abc import Callable, Iterator
from typing import Any

Emit = Callable[[str, dict[str, Any]], bool]
_DONE = object()


def threaded_stream(
    produce: Callable[[Emit], None], maxsize: int = 256
) -> Iterator[tuple[str, dict[str, Any]]]:
    q: queue.Queue[Any] = queue.Queue(maxsize=maxsize)
    cancelled = threading.Event()

    def emit(event: str, data: dict[str, Any]) -> bool:
        if cancelled.is_set():
            return False
        q.put((event, data))
        return True

    def worker() -> None:
        try:
            produce(emit)
        except Exception as e:  # noqa: BLE001 - surfaced to the consumer
            q.put(e)
        finally:
            q.put(_DONE)

    threading.Thread(target=contextvars.copy_context().run, args=(worker,), daemon=True).start()
    try:
        while (item := q.get()) is not _DONE:
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        cancelled.set()
        while not q.empty():  # unblock a producer waiting on a full queue
            q.get_nowait()
