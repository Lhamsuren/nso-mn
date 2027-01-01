"""Exceptions shared by the library and CLI."""

from typing import Optional


class NSOError(Exception):
    """Request or response error with an optional HTTP status."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(NSOError):
    """PxWeb returned 400 or 404."""


class SelectionError(NSOError):
    """Invalid dimension, category or period selection."""
