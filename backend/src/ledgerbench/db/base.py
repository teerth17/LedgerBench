"""Shared ORM metadata for LedgerBench migrations."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base class for LedgerBench ORM models."""
