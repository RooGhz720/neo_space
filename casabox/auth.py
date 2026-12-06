"""Authentication and session token helpers for NeoSpace."""

from __future__ import annotations

import datetime as dt
import functools
import os
from typing import Any, Callable

import bcrypt
import jwt
from flask import Request, jsonify, request

from .config import load_config, update_config

COOKIE_NAME = "neospace_token"
TOKEN_TTL_HOURS = 24 * 7


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_token(username: str, secret_key: str) -> str:
    """Issue a signed JWT session token."""
    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "sub": username,
        "iat": now,
        "exp": now + dt.timedelta(hours=TOKEN_TTL_HOURS),
    }
    return jwt.encode(payload, secret_key, algorithm="HS256")


def decode_token(token: str, secret_key: str) -> dict[str, Any] | None:
    """Validate and decode a JWT session token."""
    if not token:
        return None
    try:
        return jwt.decode(token, secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None


def extract_token(req: Request) -> str:
    """Extract JWT token from cookie, Authorization header, or query param."""
    cookie_tok = req.cookies.get(COOKIE_NAME, "")
    if cookie_tok:
        return cookie_tok
    auth_header = req.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:].strip()
    return req.args.get("token", "").strip()


def is_authenticated(req: Request) -> tuple[bool, dict[str, Any]]:
    """Check whether the incoming request is authenticated."""
    cfg = load_config()
    if os.environ.get("NEOSPACE_AUTH_DISABLED") == "1" or os.environ.get("CASALITE_AUTH_DISABLED") == "1":
        return True, {"sub": cfg["auth"].get("username", "admin"), "auth_enabled": False}

    auth_cfg = cfg.get("auth", {})
    if not auth_cfg.get("enabled", True):
        return True, {"sub": auth_cfg.get("username", "admin"), "auth_enabled": False}

    if not auth_cfg.get("setup_completed", False):
        return False, {"setup_required": True}

    token = extract_token(req)
    payload = decode_token(token, cfg["secret_key"])
    if not payload:
        return False, {"setup_required": False}
    return True, payload


def complete_initial_setup(username: str, password: str) -> dict[str, Any]:
    """Configure the initial admin user and password."""
    clean_user = username.strip() or "admin"
    if len(password) < 4:
        raise ValueError("Password minimal 4 karakter.")

    def _mutate(cfg: dict[str, Any]) -> None:
        if cfg["auth"].get("setup_completed"):
            raise PermissionError("Setup awal sudah selesai.")
        cfg["auth"]["username"] = clean_user
        cfg["auth"]["password_hash"] = hash_password(password)
        cfg["auth"]["setup_completed"] = True
        cfg["auth"]["enabled"] = True

    return update_config(_mutate)


def change_admin_credentials(
    current_password: str, new_username: str | None, new_password: str | None
) -> dict[str, Any]:
    """Update admin username and/or password after verifying current password."""
    cfg = load_config()
    if not verify_password(current_password, cfg["auth"].get("password_hash", "")):
        raise PermissionError("Password saat ini salah.")

    def _mutate(c: dict[str, Any]) -> None:
        if new_username and new_username.strip():
            c["auth"]["username"] = new_username.strip()
        if new_password:
            if len(new_password) < 4:
                raise ValueError("Password baru minimal 4 karakter.")
            c["auth"]["password_hash"] = hash_password(new_password)

    return update_config(_mutate)


def update_user_profile(display_name: str | None = None, avatar_url: str | None = None) -> dict[str, Any]:
    """Update user display name and/or avatar URL."""

    def _mutate(cfg: dict[str, Any]) -> None:
        if display_name is not None and display_name.strip():
            cfg["auth"]["display_name"] = display_name.strip()[:40]
        if avatar_url is not None:
            cfg["auth"]["avatar_url"] = avatar_url

    return update_config(_mutate)


def require_auth(fn: Callable) -> Callable:
    """Flask route decorator enforcing authentication."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        ok, info = is_authenticated(request)
        if not ok:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": "Unauthorized",
                        "setup_required": info.get("setup_required", False),
                    }
                ),
                401,
            )
        return fn(*args, **kwargs)

    return wrapper
