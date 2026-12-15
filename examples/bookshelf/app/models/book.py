from __future__ import annotations

from datetime import datetime
from typing import Optional

from kitsune.database import Model


class Book(Model):
    """A Pyloquent model on the shared Hoshiko database (the DB binding)."""

    __table__ = "books"
    __fillable__ = ["title", "author", "pages"]

    id: Optional[int] = None
    title: str
    author: str
    pages: int = 0
    reads: int = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
