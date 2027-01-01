"""Username/password authentication, session cookies, and admin user management."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

SESSION_COOKIE_NAME = "nsw_cam_session"
_PBKDF2_ITERATIONS = 120_000
_SESSION_TTL_HOURS = 24 * 7


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt_bytes = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt_bytes.hex()}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters_s, salt_hex, hash_hex = stored.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iters_s),
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


class AuthManager:
    """Thread-safe file-backed user store and in-memory session manager."""

    def __init__(self, users_file: Path) -> None:
        self.users_file = Path(users_file)
        self._lock = threading.Lock()
        self._users: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        self.bootstrap_password: str | None = None
        self._load_or_bootstrap()

    def _load_or_bootstrap(self) -> None:
        with self._lock:
            if self.users_file.exists():
                try:
                    raw = json.loads(self.users_file.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and raw:
                        self._users = raw
                        return
                except Exception:
                    pass

            admin_user = os.getenv("EXPLORER_ADMIN_USER", "admin").strip() or "admin"
            admin_pass = os.getenv("EXPLORER_ADMIN_PASSWORD", "").strip()
            if not admin_pass:
                admin_pass = "Admin@" + secrets.token_hex(4)
                self.bootstrap_password = admin_pass
            self._users = {
                admin_user: {
                    "username": admin_user,
                    "role": "admin",
                    "active": True,
                    "password_hash": _hash_password(admin_pass),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "last_login": None,
                }
            }
            self._save_locked()

    def _save_locked(self) -> None:
        self.users_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.users_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._users, indent=2), encoding="utf-8")
        tmp.replace(self.users_file)

    @staticmethod
    def _public_user(u: dict[str, Any]) -> dict[str, Any]:
        return {
            "username": u["username"],
            "role": u["role"],
            "active": bool(u.get("active", True)),
            "created_at": u.get("created_at"),
            "last_login": u.get("last_login"),
        }

    def authenticate(self, username: str, password: str) -> tuple[str, dict[str, Any]] | None:
        uname = (username or "").strip()
        with self._lock:
            user = self._users.get(uname)
            if not user or not user.get("active", True):
                return None
            if not _verify_password(password or "", user.get("password_hash", "")):
                return None
            user["last_login"] = datetime.now(timezone.utc).isoformat()
            self._save_locked()

            token = secrets.token_urlsafe(32)
            expires = datetime.now(timezone.utc) + timedelta(hours=_SESSION_TTL_HOURS)
            self._sessions[token] = {
                "username": uname,
                "expires_at": expires,
            }
            return token, self._public_user(user)

    def get_session_user(self, cookie_header: str | None) -> dict[str, Any] | None:
        if not cookie_header:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header)
        except Exception:
            return None
        morsel = cookie.get(SESSION_COOKIE_NAME)
        if not morsel or not morsel.value:
            return None
        token = morsel.value
        with self._lock:
            sess = self._sessions.get(token)
            if not sess:
                return None
            if datetime.now(timezone.utc) >= sess["expires_at"]:
                self._sessions.pop(token, None)
                return None
            user = self._users.get(sess["username"])
            if not user or not user.get("active", True):
                self._sessions.pop(token, None)
                return None
            return self._public_user(user)

    def logout(self, cookie_header: str | None) -> None:
        if not cookie_header:
            return
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header)
        except Exception:
            return
        morsel = cookie.get(SESSION_COOKIE_NAME)
        if morsel and morsel.value:
            with self._lock:
                self._sessions.pop(morsel.value, None)

    def _revoke_user_sessions_locked(self, username: str) -> None:
        dead = [tok for tok, s in self._sessions.items() if s.get("username") == username]
        for tok in dead:
            self._sessions.pop(tok, None)

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public_user(u) for u in sorted(self._users.values(), key=lambda x: x["username"])]

    def create_user(self, username: str, password: str, role: str = "user") -> dict[str, Any]:
        uname = (username or "").strip()
        if not uname or len(uname) < 2 or not all(c.isalnum() or c in "._-@" for c in uname):
            raise ValueError("Username must be at least 2 characters (letters, numbers, . _ - @).")
        if not password or len(password) < 6:
            raise ValueError("Password must be at least 6 characters.")
        norm_role = "admin" if role == "admin" else "user"
        with self._lock:
            if uname in self._users:
                raise ValueError(f"User '{uname}' already exists.")
            user = {
                "username": uname,
                "role": norm_role,
                "active": True,
                "password_hash": _hash_password(password),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "last_login": None,
            }
            self._users[uname] = user
            self._save_locked()
            return self._public_user(user)

    def update_user(
        self,
        username: str,
        *,
        password: str | None = None,
        role: str | None = None,
        active: bool | None = None,
        acting_admin: str | None = None,
    ) -> dict[str, Any]:
        uname = (username or "").strip()
        with self._lock:
            user = self._users.get(uname)
            if not user:
                raise KeyError(f"User '{uname}' not found.")
            if acting_admin and uname == acting_admin:
                if active is False:
                    raise ValueError("You cannot disable your own admin account.")
                if role is not None and role != "admin":
                    raise ValueError("You cannot remove admin role from your own account.")
            if password:
                if len(password) < 6:
                    raise ValueError("Password must be at least 6 characters.")
                user["password_hash"] = _hash_password(password)
                self._revoke_user_sessions_locked(uname)
            if role in ("admin", "user"):
                user["role"] = role
            if active is not None:
                user["active"] = bool(active)
                if not user["active"]:
                    self._revoke_user_sessions_locked(uname)
            self._save_locked()
            return self._public_user(user)

    def delete_user(self, username: str, acting_admin: str | None = None) -> None:
        uname = (username or "").strip()
        with self._lock:
            if acting_admin and uname == acting_admin:
                raise ValueError("You cannot delete your own admin account.")
            if uname not in self._users:
                raise KeyError(f"User '{uname}' not found.")
            self._users.pop(uname)
            self._revoke_user_sessions_locked(uname)
            self._save_locked()
