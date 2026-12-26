from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

from anyio import to_thread
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from starlette.middleware.base import RequestResponseEndpoint

from app.audit import ZERO_HASH
from app.config import get_settings
from app.db import Base, SessionLocal, engine, validate_pool_capacity
from app.models import AuditChain
from app.routers import (
    admin,
    assets,
    attachments,
    auth,
    backup,
    deviations,
    exports,
    imports,
    operations,
    protocols,
    raw_data,
    reports,
    signatures,
    sync,
    templates,
    workflows,
)
from app.services.execution import VersionConflict

settings = get_settings()
MAINTENANCE_WRITE_ENDPOINTS = {
    "/api/auth/login",
    "/api/auth/refresh",
    "/api/admin/backups",
    "/api/admin/archive",
    "/api/admin/restore",
}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    validate_pool_capacity(
        settings.database_url,
        settings.database_pool_size,
        settings.database_max_overflow,
        to_thread.current_default_thread_limiter().total_tokens,
    )
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    if settings.auto_create_tables:
        Base.metadata.create_all(engine)
        with SessionLocal() as db:
            if db.scalar(select(AuditChain).where(AuditChain.id == 1)) is None:
                db.add(AuditChain(id=1, last_hash=ZERO_HASH, last_event_id=None))
                db.commit()
    yield


app = FastAPI(
    title="QServe API",
    version="0.1.0",
    docs_url="/api/docs" if settings.docs_enabled else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if settings.docs_enabled else None,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID", "Idempotency-Key"],
    expose_headers=["X-Request-ID"],
)


@app.middleware("http")
async def security_context(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request_id = request.headers.get("X-Request-ID", str(uuid4()))
    request.state.request_id = request_id
    maintenance_write = request.method not in {"GET", "HEAD", "OPTIONS"} and (
        request.url.path not in MAINTENANCE_WRITE_ENDPOINTS
    )
    response: Response
    if settings.maintenance_mode and maintenance_write:
        response = JSONResponse(status_code=503, content={"detail": "Maintenance mode active"})
    else:
        response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(self), geolocation=(), microphone=()"
    return response


@app.exception_handler(VersionConflict)
async def version_conflict_handler(request: Request, exc: VersionConflict) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "detail": "Version conflict",
            "entity_id": str(exc.entity_id),
            "current_version": exc.current_version,
        },
    )


@app.get("/health/live", tags=["health"])
def live() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/health/ready", tags=["health"])
def ready() -> dict[str, str]:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return {"status": "ready"}


app.include_router(auth.router)
app.include_router(backup.router)
app.include_router(assets.router)
app.include_router(attachments.router)
app.include_router(imports.router)
app.include_router(operations.router)
app.include_router(templates.router)
app.include_router(workflows.router)
app.include_router(protocols.router)
app.include_router(raw_data.router)
app.include_router(reports.router)
app.include_router(sync.router)
app.include_router(deviations.router)
app.include_router(exports.router)
app.include_router(signatures.router)
app.include_router(admin.router)
