"""Worker process entry point: `python -m app.worker`.

Runs the outbox relay + job consumer. Handles SIGTERM for graceful shutdown in Kubernetes:
stop taking new jobs, let in-flight jobs finish, exit.
"""
from __future__ import annotations

import signal
import threading

from prometheus_client import start_http_server

from app.container import Container
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.metrics import REGISTRY


def main() -> None:
    configure_logging()
    settings = get_settings()
    container = Container(settings)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    start_http_server(9100, registry=REGISTRY)  # worker metrics for Prometheus / HPA on queue lag
    try:
        container.runner.run_forever(stop, concurrency=settings.worker_concurrency)
    finally:
        container.shutdown()


if __name__ == "__main__":
    main()
