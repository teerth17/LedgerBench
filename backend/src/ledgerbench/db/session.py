"""Session factory and managed FastAPI session dependency."""

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Configure independent sessions bound to the application engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db_session(request: Request) -> Iterator[Session]:
    """Close each session and roll back any unfinished transaction."""
    factory: sessionmaker[Session] = request.app.state.session_factory
    with factory() as session:
        yield session
