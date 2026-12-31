"""Service entry point: python -m app.main"""

from __future__ import annotations

import logging
import os
import threading

import uvicorn

from app import printers
from app.cli import data_dir
from app.store import Store
from app.web import create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("fontTools", "weasyprint", "httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    store = Store(data_dir())
    app = create_app(store, os.environ.get("APP_PASSWORD", ""))
    threading.Thread(target=printers.restore, args=(store.printers(),), daemon=True).start()
    # One process only: the scheduler and the build lock live in memory.
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"),
                port=int(os.environ.get("PORT", "8080")), log_config=None, access_log=False)


if __name__ == "__main__":
    main()
