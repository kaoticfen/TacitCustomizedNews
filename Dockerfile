FROM python:3.13-slim-trixie

# Pango: PDF layout. The rest is a private CUPS print server with drivers for
# driverless (IPP), older Brother laser, PCL and PostScript printers.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-liberation fonts-dejavu-core \
        cups cups-client cups-filters cups-ipp-utils ghostscript poppler-utils \
        printer-driver-brlaser \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --create-home --groups lpadmin brief \
    && install -d -o brief -g brief /data

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/srv/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 DATA_DIR=/data
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache

COPY docker/cupsd.conf /etc/cups/cupsd.conf
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
COPY app ./app

VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD ["python", "-c", "import os,urllib.request as r; r.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/healthz', timeout=4)"]
ENTRYPOINT ["sh", "/usr/local/bin/entrypoint.sh"]
CMD ["python", "-m", "app.main"]
