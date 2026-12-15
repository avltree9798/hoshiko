from __future__ import annotations

from datetime import datetime
from typing import Optional

from kitsune.database import Model


class Invite(Model):
    """A one-time sign-up link. Only a SHA-256 digest of its code is stored."""

    __table__ = "invites"
    __fillable__ = ["code_digest", "note", "created_by", "expires_at", "used_at", "used_by"]

    id: Optional[int] = None
    code_digest: str
    note: Optional[str] = None
    created_by: int
    expires_at: datetime
    used_at: Optional[datetime] = None
    used_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
