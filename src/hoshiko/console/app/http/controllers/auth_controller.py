"""Sign-up, sign-in and sign-out.

The operator authorizes the first account with a local setup code. After that, a new
account needs a one-time invite link from someone already signed in: every
account can deploy code to the server, so sign-up is never open to strangers.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from kitsune.facades import Auth, Hash, RateLimiter
from kitsune.helpers import redirect, view
from kitsune.validation import Password, ValidationException

from hoshiko import get_env

from app.http.controllers.controller import Controller
from app.models.invite import Invite
from app.models.user import User
from app.services import hoshiko

MAX_ATTEMPTS = 5
DECAY_SECONDS = 300


def client_ip(request) -> str:
    # The admin server replaces any X-Forwarded-For sent by the browser with the real peer address.
    return (request.header("x-forwarded-for") or "unknown").split(",")[-1].strip()


def digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


async def find_invite(code: str | None) -> Invite | None:
    if not code:
        return None
    invite = await Invite.where("code_digest", digest(code)).first()
    if invite is None or invite.used_at is not None:
        return None
    expires = invite.expires_at
    if isinstance(expires, str):
        expires = datetime.fromisoformat(expires)
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return invite if expires > datetime.now(timezone.utc) else None


class AuthController(Controller):
    async def show_login(self, request):
        if await User.count() == 0:
            return redirect("/register")
        return view("auth/login")

    async def login(self, request):
        data = await request.validate({"email": "required|email", "password": "required|string"})
        email = data["email"].strip().lower()
        key = f"login:{client_ip(request)}:{email}"
        if await RateLimiter.too_many_attempts(key, MAX_ATTEMPTS):
            seconds = await RateLimiter.available_in(key)
            return redirect("/login").with_errors({"email": [f"Too many attempts. Try again in {seconds} seconds."]}) \
                .with_input({"email": email})
        if not await Auth.attempt({"email": email, "password": data["password"]}, remember=bool(request.input("remember"))):
            await RateLimiter.hit(key, DECAY_SECONDS)
            return redirect("/login").with_errors({"email": ["That email and password do not match an account."]}) \
                .with_input({"email": email})
        await RateLimiter.clear(key)
        return redirect("/")

    async def show_register(self, request):
        first = await User.count() == 0
        code = request.query("invite")
        invite = None if first else await find_invite(code)
        return view("auth/register", {"first": first, "invite": code if invite else None,
                                      "invalid": bool(code) and invite is None and not first})

    async def register(self, request):
        key = f"register:{client_ip(request)}"
        if await RateLimiter.too_many_attempts(key, 10):
            return redirect("/register").with_errors({"email": ["Too many sign-ups from this address. Try later."]})
        await RateLimiter.hit(key, 3600)
        try:
            data = await request.validate({
                "name": "required|string|max:100",
                "email": "required|email|max:255",
                "password": ["required", "confirmed", Password.min(10)],
            })
        except ValidationException as exc:
            if request.input("setup_code") is None or request.expects_json():
                raise
            # Kitsune's default validation handler flashes unknown form fields, including setup codes.
            return redirect("/register").with_errors(exc.errors).with_input({
                name: request.input(name) for name in ("name", "email")
            })
        email = data["email"].strip().lower()
        first = await User.count() == 0
        if first:
            code = request.input("setup_code")
            if not isinstance(code, str) or len(code) > 64 or not code.isascii():
                return self._invalid_setup_code()
            if not (await hoshiko.call("console_setup_check", code=code.strip()))["valid"]:
                return self._invalid_setup_code()
            now = datetime.now(timezone.utc)
            # Check that the table is empty in the same statement that creates the owner.
            row = await get_env().DB.prepare(
                "INSERT INTO users (name, email, password, role, created_at, updated_at) "
                "SELECT ?, ?, ?, 'owner', ?, ? WHERE NOT EXISTS (SELECT 1 FROM users) RETURNING id"
            ).bind(data["name"].strip(), email, Hash.make(data["password"]), now.isoformat(), now.isoformat()).first()
            if row is None:
                return redirect("/login")
            await Auth.login(await User.find(row["id"]))
            return redirect("/")
        invite = await find_invite(request.input("invite"))
        if invite is None:
            return redirect("/register").with_errors(
                {"email": ["Sign-up needs a valid invite link from someone on this server."]})
        if await User.where("email", email).exists():
            target = f"/register?invite={request.input('invite')}"
            return redirect(target).with_errors({"email": ["An account with this email already exists."]}) \
                .with_input({"name": data["name"]})
        now = datetime.now(timezone.utc)
        # Claim the one-time invite atomically so two concurrent sign-ups cannot both use it.
        claim = await get_env().DB.prepare(
            "UPDATE invites SET used_at = ?, updated_at = ? WHERE id = ? AND used_at IS NULL"
        ).bind(now.isoformat(), now.isoformat(), invite.id).run()
        if claim.changes != 1:
            return redirect("/register").with_errors(
                {"email": ["Sign-up needs a valid invite link from someone on this server."]})
        user = await User.create({"name": data["name"].strip(), "email": email,
                                  "password": Hash.make(data["password"]), "role": "member"})
        invite.used_at = now
        invite.used_by = user.id
        await invite.save()
        await Auth.login(user)
        return redirect("/")

    @staticmethod
    def _invalid_setup_code():
        return redirect("/register").with_errors({"setup_code": ["Enter a valid dashboard setup code."]})

    async def logout(self, request):
        await Auth.logout()
        request.session.invalidate()
        request.session.regenerate_token()
        return redirect("/login")
