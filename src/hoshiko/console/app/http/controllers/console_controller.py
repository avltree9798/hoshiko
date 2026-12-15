"""The dashboard's JSON API. Each action is one operation on the server's management socket."""

from __future__ import annotations

from kitsune.helpers import response, view

from app.http.controllers.controller import Controller
from app.services import hoshiko
from app.services.hoshiko import ServerError


async def op(name: str, body: bytes = b"", **fields):
    try:
        return await hoshiko.call(name, body, **fields)
    except ServerError as exc:
        return response({"error": str(exc)}, 400)


def _text(value, limit: int = 4096) -> str | None:
    return value[:limit] if isinstance(value, str) else None


class ConsoleController(Controller):
    async def home(self, request):
        user = await request.user()
        return view("dashboard", {"user": user})

    async def status(self, request):
        return await op("status")

    async def rollback(self, request):
        version = request.input("version")
        return await op("rollback", app=_text(request.input("app")),
                        version=int(version) if isinstance(version, (int, str)) and str(version).isdigit() else None)

    async def secrets(self, request):
        return await op("secret_list", app=_text(request.query("app")))

    async def put_secret(self, request):
        return await op("secret_put", app=_text(request.input("app")), name=_text(request.input("name")),
                        value=_text(request.input("value"), 5 * 1024 + 1))

    async def delete_secret(self, request):
        return await op("secret_delete", app=_text(request.query("app")), name=_text(request.query("name")))

    async def d1(self, request):
        return await op("db_execute", app=_text(request.input("app")), database=_text(request.input("database")),
                        sql=_text(request.input("sql"), 1024 * 1024))

    async def trigger(self, request):
        return await op("trigger_scheduled", app=_text(request.input("app")), cron=_text(request.input("cron")))

    # -- code editor -------------------------------------------------------------------------------------
    async def workspace(self, request):
        return await op("workspace_info", app=_text(request.query("app")))

    async def read_file(self, request):
        return await op("workspace_read", app=_text(request.query("app")), path=_text(request.query("path")))

    async def write_file(self, request):
        return await op("workspace_write", app=_text(request.input("app")), path=_text(request.input("path")),
                        content=request.input("content") if isinstance(request.input("content"), str) else None)

    async def delete_file(self, request):
        return await op("workspace_delete", app=_text(request.query("app")), path=_text(request.query("path")))

    async def reset_workspace(self, request):
        return await op("workspace_reset", app=_text(request.input("app")))

    async def deploy_workspace(self, request):
        user = await request.user()
        return await op("job_deploy", source="workspace", app=_text(request.input("app")), by=user.email)

    # -- uploads, jobs and logs ----------------------------------------------------------------------------
    async def upload_ticket(self, request):
        """Archives can be larger than a hoshi request, so the browser sends them to the admin server itself,
        with a one-time ticket issued here."""
        user = await request.user()
        return await op("upload_ticket", by=user.email, index_url=_text(request.input("index_url")))

    async def job(self, request, job_id: str):
        return await op("job_poll", id=_text(job_id, 64), after=request.integer("after"))

    async def logs(self, request):
        return await op("logs_since", after=request.integer("after"), app=_text(request.query("app")))
