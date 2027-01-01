"""Exceptions shared by the library and CLI."""

from typing import Optional


class NSOError(Exception):
    """Request or response error with an optional HTTP status."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(NSOError):
    """Table or folder not found."""


class SelectionError(NSOError):
    """Invalid dimension, category or period selection."""


class QueryError(NSOError):
    """PxWeb rejected a POST selection."""


class QueryTooLargeError(NSOError):
    """The planned download exceeds a request budget."""
