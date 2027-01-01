"""Automated tests for Genetec Web SDK adapter, web endpoints, and Clearance export."""

from __future__ import annotations

import io
import json
import threading
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

from nsw_cam_archive import web
from nsw_cam_archive.config import ModuleConfig
from nsw_cam_archive.integrations.genetec_websdk import GenetecWebSdkClient
from tests.mock_genetec import start_mock_server


def _cfg(base_url: str, mapping_file: str = "config/genetec_mapping.example.json") -> ModuleConfig:
    return ModuleConfig(
        genetec_enabled=True,
        genetec_base_url=base_url,
        genetec_username="sdk_user",
        genetec_password="sdk_pass",
        genetec_app_id="test-app",
        genetec_verify_tls=False,
        genetec_mapping_file=mapping_file,
    )


def test_genetec_auth_refresh_events_alarms_and_bookmarks() -> None:
    srv, state, _ = start_mock_server()
    try:
        base_url = f"http://127.0.0.1:{srv.server_address[1]}"
        client = GenetecWebSdkClient(_cfg(base_url))

        # Initial status & auth
        st = client.status()
        assert st["connected"] is True
        assert st["mode"] == "connected"
        assert st["mapped_cameras"] >= 1

        # Custom event + dedup
        r1 = client.raise_custom_event(1001, "guid-1", "Queue detected", dedup_key="haz-1")
        r2 = client.raise_custom_event(1001, "guid-1", "Queue detected", dedup_key="haz-1")
        assert r1["ok"] is True
        assert r2.get("deduplicated") is True
        assert len(state.custom_events) == 1

        # Force 401 refresh by invalidating current token
        state.valid_tokens.clear()
        r3 = client.trigger_alarm(2001, "guid-1", context={"severity": "high"}, dedup_key="alm-1")
        assert r3["ok"] is True
        assert len(state.alarms) == 1

        # Bookmark creation
        r4 = client.create_bookmark(
            "00000000-0000-0000-0000-000000000001",
            "2026-12-30T00:00:00Z",
            "Old Windsor Rd wet_road",
            metadata={"sha256": "abc123"},
        )
        assert r4["ok"] is True
        assert state.bookmarks[0]["CameraId"] == "00000000-0000-0000-0000-000000000001"
        assert state.bookmarks[0]["Data"]["sha256"] == "abc123"
    finally:
        srv.shutdown()
        srv.server_close()


def test_genetec_fail_open_when_unreachable() -> None:
    client = GenetecWebSdkClient(_cfg("http://127.0.0.1:59999"))
    st = client.status()
    assert st["connected"] is False
    assert st["mode"] == "offline"
    res = client.create_bookmark("guid-x", "2026-12-30T00:00:00Z", "offline test")
    assert res["ok"] is False


def test_web_healthz_bookmark_and_clearance_export() -> None:
    gen_srv, gen_state, _ = start_mock_server()
    web_srv = ThreadingHTTPServer(("127.0.0.1", 0), web.ExplorerHandler)
    web_thread = threading.Thread(target=web_srv.serve_forever, daemon=True)
    web_thread.start()
    try:
        gen_url = f"http://127.0.0.1:{gen_srv.server_address[1]}"
        web.reload_runtime(_cfg(gen_url))
        web_base = f"http://127.0.0.1:{web_srv.server_address[1]}"

        # /healthz
        hz = json.loads(urllib.request.urlopen(f"{web_base}/healthz", timeout=5).read())
        assert hz["status"] == "ok"
        assert hz["genetec"]["mode"] == "connected"

        # POST /api/genetec/bookmark
        req = urllib.request.Request(
            f"{web_base}/api/genetec/bookmark",
            data=json.dumps(
                {
                    "camera_id": "9a00825c-f068-4239-adfb-f258bde9202a",
                    "timestamp": "2026-12-30T00:00:00Z",
                    "message": "Test bookmark",
                    "sha256": "deadbeef",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        bm_res = json.loads(urllib.request.urlopen(req, timeout=5).read())
        assert bm_res["ok"] is True
        assert len(gen_state.bookmarks) == 1

        # Clearance ZIP export if archive exists locally
        archive_dir = Path("data/archive/index")
        if archive_dir.exists() and list(archive_dir.glob("*.jsonl")):
            zbytes = urllib.request.urlopen(
                f"{web_base}/api/export?cam_id=9a00825c-f068-4239-adfb-f258bde9202a&limit=3&format=clearance",
                timeout=30,
            ).read()
            with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
                names = set(zf.namelist())
                assert "evidence_manifest.json" in names
                assert "report.html" in names
                assert "frames/frame_001.jpg" in names
                manifest = json.loads(zf.read("evidence_manifest.json").decode("utf-8"))
                assert manifest["clearance_compatible"] is True
                assert manifest["export_format"] == "clearance"
    finally:
        web.reload_runtime(ModuleConfig.from_env())
        web_srv.shutdown()
        web_srv.server_close()
        gen_srv.shutdown()
        gen_srv.server_close()
