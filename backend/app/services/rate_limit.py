from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, Request
from sqlalchemy import case, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.dependencies import AuthContext, get_auth_context
from app.models import RateLimitBucket, utcnow
from app.security import as_utc


def window_start(value: datetime, seconds: int) -> datetime:
    epoch = int(value.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, UTC)


def atomic_bucket_count(db: Session, key: str, started: datetime) -> int | None:
    count_expression = case(
        (RateLimitBucket.window_started_at == started, RateLimitBucket.count + 1),
        else_=1,
    )
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        pg_statement = (
            pg_insert(RateLimitBucket)
            .values(key=key, window_started_at=started, count=1)
            .on_conflict_do_update(
                index_elements=["key"],
                set_={"window_started_at": started, "count": count_expression},
            )
            .returning(RateLimitBucket.count)
        )
        return int(db.scalar(pg_statement) or 0)
    if db.get_bind().dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        sqlite_statement = (
            sqlite_insert(RateLimitBucket)
            .values(key=key, window_started_at=started, count=1)
            .on_conflict_do_update(
                index_elements=["key"],
                set_={"window_started_at": started, "count": count_expression},
            )
            .returning(RateLimitBucket.count)
        )
        return int(db.scalar(sqlite_statement) or 0)
    return None


def check_rate_limit(db: Session, request: Request, scope: str, identity: str) -> None:
    settings = get_settings()
    limits = {
        "login": settings.rate_limit_login,
        "refresh": settings.rate_limit_refresh,
        "sync": settings.rate_limit_sync,
        "sensitive": settings.rate_limit_sensitive,
    }
    limit = limits.get(scope, settings.rate_limit_sensitive)
    if limit <= 0:
        return
    seconds = settings.rate_limit_window_seconds
    if seconds <= 0:
        raise RuntimeError("Rate limit window must be positive")
    now = utcnow()
    started = window_start(now, seconds)
    key = hashlib.sha256(f"{scope}:{identity}".encode()).hexdigest()
    count = atomic_bucket_count(db, key, started)
    if count is None:
        bucket = db.scalar(
            select(RateLimitBucket)
            .where(RateLimitBucket.key == key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if bucket is None:
            bucket = RateLimitBucket(key=key, window_started_at=started, count=0)
            db.add(bucket)
            db.flush()
        if as_utc(bucket.window_started_at) != started:
            bucket.window_started_at = started
            bucket.count = 0
        bucket.count += 1
        count = bucket.count
    if count > limit:
        db.commit()
        raise HTTPException(
            status_code=429, detail="Rate limit exceeded", headers={"Retry-After": str(seconds)}
        )
    db.commit()


def anonymous_rate_limit(scope: str) -> Callable[..., None]:
    def dependency(request: Request, db: Session = Depends(get_db)) -> None:
        identity = request.client.host if request.client else "unknown"
        check_rate_limit(db, request, scope, identity)

    return dependency


def authenticated_rate_limit(scope: str) -> Callable[..., None]:
    def dependency(
        request: Request,
        db: Session = Depends(get_db),
        context: AuthContext = Depends(get_auth_context),
    ) -> None:
        check_rate_limit(db, request, scope, str(context.user.id))

    return dependency
