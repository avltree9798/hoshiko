from __future__ import annotations

from datetime import datetime
from typing import Optional

from kitsune.auth import Authenticatable
from kitsune.database import Model


class User(Authenticatable, Model):
    """Someone who can sign in to the dashboard. Every user has full control of the server."""

    __table__ = "users"
    __fillable__ = ["name", "email", "password", "role"]
    __hidden__ = ["password", "remember_token"]

    id: Optional[int] = None
    name: str
    email: str
    password: str = ""
    role: str = "member"  # "owner" (the first account) or "member"
    remember_token: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"
