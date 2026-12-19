"""Team members, invites and personal API tokens."""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

from kitsune.helpers import abort, redirect, view

from app.http.controllers.auth_controller import digest
from app.http.controllers.controller import Controller
from app.models.invite import Invite
from app.models.user import User
from app.services import hoshiko
from app.services.hoshiko import ServerError

INVITE_DAYS = 7


def _prefix(user) -> str:
    return f"u{user.id}."


def _principal(user) -> str:
    return f"{'owner' if user.is_owner else 'user'}:{user.id}"


def _when(ts) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _base_url(request) -> str:
    url = request.url
    return f"{url.scheme}://{url.netloc}"


class TeamController(Controller):
    async def index(self, request):
        user = await request.user()
        members = await User.order_by("id").get()
        invites = await Invite.where_null("used_at").order_by("id", "desc").get()
        now = datetime.now(timezone.utc)

        def live(invite):
            expires = invite.expires_at
            if isinstance(expires, str):
                expires = datetime.fromisoformat(expires)
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            return expires > now

        return view("team", {"user": user, "members": list(members),
                             "invites": [i for i in invites if live(i)],
                             "new_link": request.session.get("invite_link")})

    async def invite(self, request):
        user = await request.user()
        if not user.is_owner: abort(403, "Only the owner can invite people.")
        data = await request.validate({"note": "nullable|string|max:100"})
        code = secrets.token_urlsafe(24)
        await Invite.create({"code_digest": digest(code), "note": (data.get("note") or "").strip() or None,
                             "created_by": user.id,
                             "expires_at": datetime.now(timezone.utc) + timedelta(days=INVITE_DAYS)})
        return redirect("/team").with_("invite_link", f"{_base_url(request)}/register?invite={code}")

    async def revoke_invite(self, request, invite_id: int):
        if not (await request.user()).is_owner: abort(403, "Only the owner can revoke invites.")
        invite = await Invite.find(invite_id)
        if invite is not None and invite.used_at is None:
            await invite.delete()
        return redirect("/team").with_("status", "Invite revoked.")

    async def access(self, request, user_id: int):
        user = await request.user()
        if not user.is_owner: abort(403, "Only the owner can change access.")
        member = await User.find(user_id)
        if member is None or member.is_owner: abort(400, "Choose a team member.")
        application = request.input('application') or '*'
        capability = request.input('capability') or 'read'
        presets = {'read':['read'], 'deploy':['read','deploy','invoke'], 'manage':['read','deploy','settings','secrets','storage','queues','invoke','preview','workflow'], 'none':[]}
        if capability not in presets: abort(400, 'Choose a valid access level.')
        try:
            await hoshiko.call('access_manage', action='set', principal=f'user:{member.id}', policy={application:presets[capability]}, _principal=_principal(user))
        except ServerError as exc:
            return redirect('/team').with_errors({'note':[str(exc)]})
        # Existing personal tokens must not retain a revoked capability.
        for token in (await hoshiko.call('token_list', _principal=_principal(user))).get('tokens', []):
            if token['name'].startswith(_prefix(member)):
                await hoshiko.call('token_revoke', name=token['name'], _principal=_principal(user))
        return redirect('/team').with_('status', f'Updated access for {member.email}; their existing tokens were revoked.')

    async def remove_member(self, request, user_id: int):
        user = await request.user()
        if not user.is_owner:
            abort(403, "Only the owner can remove people.")
        member = await User.find(user_id)
        if member is None or member.id == user.id:
            return redirect("/team")
        tokens = (await hoshiko.call("token_list", _principal=_principal(user))).get("tokens", [])
        for t in tokens:
            if t["name"].startswith(f"u{member.id}."):
                await hoshiko.call("token_revoke", name=t["name"], _principal=_principal(user))
        await member.delete()
        return redirect("/team").with_("status", f"Removed {member.email} and revoked their API tokens.")


class TokenController(Controller):
    async def index(self, request):
        user = await request.user()
        try:
            tokens = (await hoshiko.call("token_list", _principal=_principal(user))).get("tokens", [])
        except ServerError as exc:
            tokens, error = [], str(exc)
        else:
            error = None
        mine = [dict(t, label=t["name"][len(_prefix(user)):], created=_when(t.get("created_at")),
                     last_used=_when(t.get("last_used_at"))) for t in tokens if t["name"].startswith(_prefix(user))]
        return view("tokens", {"user": user, "tokens": mine, "error": error,
                               "new_token": request.session.get("new_token"), "admin_url": _base_url(request)})

    async def create(self, request):
        user = await request.user()
        data = await request.validate({"label": "required|string|max:40"})
        label = re.sub(r"[^A-Za-z0-9._-]+", "-", data["label"].strip()).strip("-.") or "token"
        try:
            application = request.input('application') or '*'
            level = request.input('capability') or 'read'
            if user.is_owner:
                presets = {'read':['read'], 'deploy':['read','deploy','invoke'], 'manage':['read','deploy','settings','secrets','storage','queues','invoke','preview','workflow']}
                if level not in presets: abort(400, 'Choose a valid token scope.')
                policy = {application:presets[level]}
            else:
                policy = (await hoshiko.call('access_manage', action='get', principal=f'user:{user.id}', _principal=_principal(user)))['policy']
            result = await hoshiko.call("token_create", name=_prefix(user) + label, policy=policy, _principal=_principal(user))
        except ServerError as exc:
            return redirect("/tokens").with_errors({"label": [str(exc)]})
        return redirect("/tokens").with_("new_token", result["token"])

    async def revoke(self, request):
        user = await request.user()
        label = request.input("label") or ""
        try:
            await hoshiko.call("token_revoke", name=_prefix(user) + str(label), _principal=_principal(user))
        except ServerError as exc:
            return redirect("/tokens").with_errors({"label": [str(exc)]})
        return redirect("/tokens").with_("status", f"Revoked {label}.")
