"""Construction of the synchronous PostgreSQL engine."""

from sqlalchemy import URL, Engine, create_engine

from ledgerbench.core.config import DatabaseSettings

CONNECT_TIMEOUT_SECONDS = 3


def build_database_url(settings: DatabaseSettings) -> URL:
    """Build a structured connection URL from the database settings."""
    return URL.create(
        drivername="postgresql+psycopg",
        username=settings.user,
        password=settings.password.get_secret_value(),
        host=settings.host,
        port=settings.port,
        database=settings.db,
    )


def create_database_engine(settings: DatabaseSettings) -> Engine:
    """Create a pool that opens PostgreSQL connections on demand."""
    return create_engine(
        build_database_url(settings),
        pool_size=5,
        max_overflow=5,
        pool_timeout=5,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            "options": "-c statement_timeout=3000",
        },
        echo=False,
        hide_parameters=True,
    )
