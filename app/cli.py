"""Command line, for tuning and cron users.

    python -m app.cli build                 build, save and print today's brief
    python -m app.cli build --no-print      only write a PDF; nothing is recorded
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from app.pipeline import Pipeline, make_page
from app.store import Store


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", "data"))


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    build = parser.add_subparsers(dest="command", required=True).add_parser(
        "build", help="build today's brief")
    build.add_argument("--no-print", action="store_true",
                       help="write the PDF only; do not save, print or record anything")
    build.add_argument("--out", type=Path, default=Path("brief.pdf"),
                       help="where --no-print writes the PDF (default: %(default)s)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for noisy in ("fontTools", "weasyprint"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    store = Store(data_dir())
    if not args.no_print:
        day = Pipeline(store).run(print_after=True)
        report = store.report(day)
        print(store.pdf_path(day), "-", report["print_state"], report["print_message"])
        return 0 if report["print_state"] == "printed" else 1

    from app.brief.render import render

    settings = store.settings()
    today = datetime.now(settings.zone).date()
    page, note = make_page(settings, store.used_links(today, settings.no_repeat_days))
    args.out.write_bytes(render(page, settings, today))
    for section, story in page.sections():
        print(f"{section:9} {story.score:5.1f}  {', '.join(story.topics) or '-':24} "
              f"{story.headline}")
    print("\n".join(filter(None, [note, str(args.out)])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
