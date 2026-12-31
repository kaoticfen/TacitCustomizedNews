"""Talk to the container's private CUPS server through its command-line tools.

Printers are remembered in our own database and registered with CUPS again at
startup, so CUPS itself needs no persistent storage.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import time
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}")
HOST = re.compile(r"(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?"
                  r"(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*\.?")
QUEUE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,100}")
DEFAULT_PORTS = {"ipp": 631, "socket": 9100, "lpd": 515}
DRIVERLESS = "everywhere"


class PrinterError(Exception):
    """A message that is safe and useful to show to the user."""


def run(*command: str, timeout: float = 20) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                              env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"})
    except FileNotFoundError:
        raise PrinterError("Printing tools are not installed here.") from None
    except subprocess.TimeoutExpired:
        raise PrinterError("The printer did not answer in time.") from None
    if done.returncode:
        raise PrinterError((done.stderr or done.stdout).strip()[:400] or f"{command[0]} failed")
    return done.stdout


def available() -> bool:
    return shutil.which("lp") is not None and shutil.which("lpadmin", path="/usr/sbin:/usr/bin") \
        is not None


@lru_cache(maxsize=1)
def _drivers() -> tuple[tuple[str, str], ...]:
    found = []
    for line in run("lpinfo", "-m", timeout=60).splitlines():
        model, _, label = line.partition(" ")
        if "brlaser" in model or "sample.drv/generic" in model or "sample.drv/generpcl" in model:
            found.append((model, label.strip()))
    if not found:
        raise PrinterError("CUPS is still starting. Reload the page in a moment.")
    return tuple(sorted(found, key=lambda d: d[1].lower()))


def drivers() -> list[tuple[str, str]]:
    """(id, label) pairs a user may choose from."""
    return [(DRIVERLESS, "Automatic (most printers since about 2012)"), *_drivers()]


def build_uri(protocol: str, host: str, port: int | None, queue: str) -> str:
    if protocol not in DEFAULT_PORTS:
        raise PrinterError("Unknown connection type.")
    host = host.strip()
    if not HOST.fullmatch(host):
        raise PrinterError("Enter just the printer's IP address or hostname, "
                           "for example 192.168.1.50.")
    if port is not None and not 1 <= port <= 65535:
        raise PrinterError("The port must be between 1 and 65535.")
    address = f"{protocol}://{host}:{port or DEFAULT_PORTS[protocol]}"
    if protocol == "socket":
        return address
    queue = queue.strip().strip("/") or {"ipp": "ipp/print", "lpd": "BINARY_P1"}[protocol]
    if not QUEUE.fullmatch(queue) or ".." in queue:
        raise PrinterError("The queue name has characters that are not allowed.")
    return f"{address}/{queue}"


def register(name: str, uri: str, driver: str) -> None:
    """Add or update a printer in CUPS."""
    if not NAME.fullmatch(name):
        raise PrinterError("Use letters, digits, - and _ in the printer name.")
    if driver == DRIVERLESS and not uri.startswith("ipp"):
        raise PrinterError("The automatic driver needs the IPP connection type.")
    run("lpadmin", "-p", name, "-v", uri, "-m", driver, "-o", "printer-error-policy=retry-job",
        "-o", "printer-is-shared=false", "-E", timeout=45)


def remove(name: str) -> None:
    run("lpadmin", "-x", name)


def restore(printers: list[dict[str, str]]) -> None:
    """Register every saved printer again, waiting for CUPS to come up first."""
    if not printers or not available():
        return
    for _ in range(30):
        try:
            run("lpstat", "-r")
            break
        except PrinterError:
            time.sleep(1)
    for printer in printers:
        try:
            register(printer["name"], printer["uri"], printer["driver"])
        except PrinterError as error:
            log.error("Could not set up printer %s: %s", printer["name"], error)


def submit(name: str, pdf: Path, title: str, paper: str) -> str:
    """Queue a one-page PDF and return the job id."""
    if not NAME.fullmatch(name):
        raise PrinterError("Choose a printer first.")
    output = run("lp", "-d", name, "-t", title, "-o", f"media={paper}",
                 "-o", "sides=one-sided", "--", str(pdf))
    match = re.search(r"request id is (\S+)", output)
    if not match:
        raise PrinterError("CUPS did not return a job number.")
    return match.group(1)


def cancel(job: str) -> None:
    """Drop a job if it is still queued. Finished jobs are left alone."""
    try:
        run("cancel", job)
    except PrinterError:
        pass


def is_queued(name: str, job: str) -> bool:
    return any(line.split()[:1] == [job]
               for line in run("lpstat", "-W", "not-completed", "-o", name).splitlines())


def wait(name: str, job: str, seconds: float = 90) -> bool:
    """True once the job has been handed to the printer, False if it is still queued."""
    deadline = time.monotonic() + seconds
    while is_queued(name, job):
        if time.monotonic() > deadline:
            return False
        time.sleep(2)
    return True


def status(name: str) -> str:
    """What CUPS says about a printer, on one line."""
    lines = run("lpstat", "-p", name).splitlines()
    return re.sub(r"\s+", " ", " ".join(lines)).strip()
