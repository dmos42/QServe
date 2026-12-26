from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
if settings.database_url.startswith("sqlite"):
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        connect_args={"check_same_thread": False},
    )
else:
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=settings.database_pool_timeout_seconds,
    )
SessionLocal = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


def validate_pool_capacity(
    database_url: str, pool_size: int, max_overflow: int, thread_tokens: float
) -> None:
    if database_url.startswith("sqlite"):
        return
    capacity = pool_size + max_overflow
    if capacity < thread_tokens:
        raise RuntimeError(
            f"Database pool capacity {capacity} must be at least the worker thread limit "
            f"{thread_tokens:g}"
        )


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session
