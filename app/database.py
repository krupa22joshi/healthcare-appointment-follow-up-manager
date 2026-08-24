"""Database engine and session helpers."""
from collections.abc import Iterator

from sqlmodel import Session, SQLModel, create_engine

from app.config import settings

# check_same_thread is a SQLite-only argument; the background scheduler runs in
# a different thread from the request handlers and needs the same connection pool.
# SQLite specifics:
#   check_same_thread=False - the background scheduler runs in a different
#     thread from the request handlers and shares the connection pool.
#   timeout=30 - when two writers collide, wait for the lock instead of raising
#     "database is locked" immediately. PostgreSQL does not need either.
connect_args = (
    {"check_same_thread": False, "timeout": 30}
    if settings.DATABASE_URL.startswith("sqlite")
    else {}
)

engine = create_engine(
    settings.DATABASE_URL,
    echo=False,
    connect_args=connect_args,
    pool_pre_ping=True,
)


def init_db() -> None:
    """Create tables. In a larger project this would be an Alembic migration."""
    import app.models  # noqa: F401  (imported for its side effect: table registration)

    SQLModel.metadata.create_all(engine)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one database session per request."""
    with Session(engine) as session:
        yield session


def session_scope() -> Session:
    """Session for background jobs, which are outside the request lifecycle."""
    return Session(engine)


def is_postgres() -> bool:
    return engine.dialect.name == "postgresql"
