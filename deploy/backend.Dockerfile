FROM python:3.12-slim AS build
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
RUN pip install --no-cache-dir uv==0.13.13
WORKDIR /build
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/app ./app
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./
RUN uv sync --frozen --no-dev

FROM python:3.12-slim AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    libcairo2 \
    libffi8 \
    libgdk-pixbuf-2.0-0 \
    libharfbuzz0b \
    libjpeg62-turbo \
    libopenjp2-7 \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libwebp7 \
    libwebpdemux2 \
    postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 qserve \
    && useradd --uid 10001 --gid qserve --no-create-home --shell /usr/sbin/nologin qserve \
    && mkdir -p /var/lib/qserve \
    && chown qserve:qserve /var/lib/qserve
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY --from=build /build/app ./app
COPY --from=build /build/migrations ./migrations
COPY --from=build /build/alembic.ini ./
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    QSERVE_AUTO_CREATE_TABLES=false \
    QSERVE_DOCS_ENABLED=false \
    QSERVE_STORAGE_PATH=/var/lib/qserve
USER qserve
EXPOSE 8000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3).read()"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"]
