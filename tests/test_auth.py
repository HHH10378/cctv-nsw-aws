"""Tests for username/password auth and admin-only user management."""

from __future__ import annotations

from pathlib import Path

import pytest

from nsw_cam_archive.auth import SESSION_COOKIE_NAME, AuthManager


def test_auth_lifecycle_and_admin_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPLORER_ADMIN_USER", "boss")
    monkeypatch.setenv("EXPLORER_ADMIN_PASSWORD", "SecretPass123!")

    mgr = AuthManager(tmp_path / "users.json")

    # Admin login succeeds
    res = mgr.authenticate("boss", "SecretPass123!")
    assert res is not None
    admin_tok, admin_user = res
    assert admin_user["role"] == "admin"

    # Admin creates a regular user
    u = mgr.create_user("analyst1", "AnalystPass1!", role="user")
    assert u["username"] == "analyst1"
    assert u["role"] == "user"
    assert u["active"] is True

    # Regular user logs in
    u_res = mgr.authenticate("analyst1", "AnalystPass1!")
    assert u_res is not None
    u_tok, u_info = u_res
    assert u_info["role"] == "user"

    # Session cookie resolves
    cookie_hdr = f"{SESSION_COOKIE_NAME}={u_tok}"
    assert mgr.get_session_user(cookie_hdr)["username"] == "analyst1"

    # Disabling user immediately revokes active session
    mgr.update_user("analyst1", active=False, acting_admin="boss")
    assert mgr.get_session_user(cookie_hdr) is None
    assert mgr.authenticate("analyst1", "AnalystPass1!") is None

    # Admin cannot disable or delete self
    with pytest.raises(ValueError):
        mgr.update_user("boss", active=False, acting_admin="boss")
    with pytest.raises(ValueError):
        mgr.delete_user("boss", acting_admin="boss")

    # Admin can delete regular user
    mgr.delete_user("analyst1", acting_admin="boss")
    assert [x["username"] for x in mgr.list_users()] == ["boss"]
