"""Authentication and signed session management for KKS Technologies Attandance Calulator."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from typing import Any

from fastapi import Request

SESSION_COOKIE_NAME = "kks_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600  # 7 days


def _pbkdf2_hash(password: str, salt_hex: str) -> str:
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        120_000,
    )
    return dk.hex()


def get_session_secret(conn) -> str:
    env_secret = os.environ.get("SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret
    row = conn.execute("SELECT session_secret FROM auth_settings WHERE id = 1").fetchone()
    if row and row["session_secret"]:
        return row["session_secret"]
    new_secret = secrets.token_hex(32)
    conn.execute(
        """
        INSERT INTO auth_settings (id, username, password_hash, password_salt, session_secret, updated_at)
        VALUES (1, 'admin', '', '', ?, datetime('now'))
        ON CONFLICT(id) DO UPDATE SET session_secret = excluded.session_secret
        """,
        (new_secret,),
    )
    return new_secret


def get_auth_state(conn) -> dict[str, Any]:
    env_pw = os.environ.get("ADMIN_PASSWORD", "").strip()
    env_user = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
    row = conn.execute("SELECT username, password_hash FROM auth_settings WHERE id = 1").fetchone()
    has_db_pw = bool(row and row["password_hash"])
    username = env_user if env_pw else (row["username"] if row and row["username"] else "admin")
    needs_setup = not env_pw and not has_db_pw
    return {
        "needs_setup": needs_setup,
        "env_managed": bool(env_pw),
        "username": username,
    }


def set_db_password(conn, new_password: str, username: str = "admin") -> None:
    salt_hex = secrets.token_hex(16)
    pw_hash = _pbkdf2_hash(new_password, salt_hex)
    secret = get_session_secret(conn)
    conn.execute(
        """
        INSERT INTO auth_settings (id, username, password_hash, password_salt, session_secret, updated_at)
        VALUES (1, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(id) DO UPDATE SET
            username = excluded.username,
            password_hash = excluded.password_hash,
            password_salt = excluded.password_salt,
            updated_at = excluded.updated_at
        """,
        (username.strip() or "admin", pw_hash, salt_hex, secret),
    )


def verify_credentials(conn, username: str, password: str) -> bool:
    env_pw = os.environ.get("ADMIN_PASSWORD", "").strip()
    env_user = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
    if env_pw:
        user_ok = hmac.compare_digest(username.strip().lower(), env_user.lower())
        pw_ok = hmac.compare_digest(password, env_pw)
        return user_ok and pw_ok

    row = conn.execute(
        "SELECT username, password_hash, password_salt FROM auth_settings WHERE id = 1"
    ).fetchone()
    if not row or not row["password_hash"] or not row["password_salt"]:
        return False
    db_user = (row["username"] or "admin").strip().lower()
    if not hmac.compare_digest(username.strip().lower(), db_user):
        return False
    candidate_hash = _pbkdf2_hash(password, row["password_salt"])
    return hmac.compare_digest(candidate_hash, row["password_hash"])


def create_session_token(username: str, secret: str) -> str:
    exp = int(time.time()) + SESSION_TTL_SECONDS
    payload = f"{username}|{exp}"
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}|{sig}"


def verify_session_token(token: str | None, secret: str) -> str | None:
    if not token:
        return None
    parts = token.split("|")
    if len(parts) != 3:
        return None
    username, exp_str, sig = parts
    try:
        exp = int(exp_str)
    except ValueError:
        return None
    if exp < int(time.time()):
        return None
    payload = f"{username}|{exp_str}"
    expected_sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    return username


def is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").lower()
    return proto == "https" or request.url.scheme == "https"
