"""Standalone job worker: `uv run python -m app.worker` (use with RUN_WORKER_IN_API=false)."""

from __future__ import annotations

import logging
import signal

from app.core.tracing import configure_tracing
from app.jobs import Worker


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    configure_tracing()
    worker = Worker()
    signal.signal(signal.SIGINT, lambda *_: worker.stop())
    signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    worker.start()
    assert worker._thread is not None
    while worker._thread.is_alive():
        worker._thread.join(timeout=1)


if __name__ == "__main__":
    main()
