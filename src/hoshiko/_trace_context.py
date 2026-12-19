"""Invocation metadata inherited by child asyncio tasks; never an authority token."""
from contextvars import ContextVar
TRACE=ContextVar('hoshiko_trace',default=None)
APP=ContextVar('hoshiko_app',default=None)
REQUEST=ContextVar('hoshiko_request',default=None)
VERSION=ContextVar('hoshiko_version',default=None)
