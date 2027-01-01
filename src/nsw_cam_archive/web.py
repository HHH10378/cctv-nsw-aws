"""Lightweight stdlib web server for the NSW Traffic Camera Explorer & Genetec add-on."""

from __future__ import annotations

import json
import mimetypes
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from nsw_cam_archive.auth import SESSION_COOKIE_NAME, AuthManager
from nsw_cam_archive.config import ModuleConfig
from nsw_cam_archive.exporter import export_camera_frames_to_dir, sanitize_location
from nsw_cam_archive.integrations.genetec_websdk import GenetecWebSdkClient

ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "web"
CAMERAS_FILE = ROOT / "data" / "cameras_all.json"
GLOBAL_CAMERAS_FILE = ROOT / "data" / "cameras_global.json"
MARITIME_FILE = ROOT / "data" / "maritime_all.json"
HAZARDS_FILE = ROOT / "data" / "hazards_live.json"
CARPARKS_FILE = ROOT / "data" / "carparks_live.json"
VSS_FILE = ROOT / "data" / "vss_summaries.json"
FREIGHT_FILE = ROOT / "data" / "freight_nsw_summary.json"
ARCHIVE_DIR = ROOT / "data" / "archive"
EXPORTS_DIR = ROOT / "data" / "exports"
EXPORT_JOBS_FILE = EXPORTS_DIR / "jobs.json"
USERS_FILE = ROOT / "data" / "users.json"

_CONFIG = ModuleConfig.from_env()
_GENETEC = GenetecWebSdkClient(_CONFIG)
_AUTH = AuthManager(USERS_FILE)
_S3_CLIENT: Any = None


def _get_s3_client() -> Any:
    global _S3_CLIENT
    if _S3_CLIENT is None and _CONFIG.s3_bucket:
        import boto3

        _S3_CLIENT = boto3.client("s3")
    return _S3_CLIENT


def _read_frame_bytes(bundle: str, offset: int, length: int) -> bytes | None:
    """Read a frame from local archive disk, falling back to S3 byte-range GET when configured."""
    if not bundle or length <= 0:
        return None
    bundle_path = (ARCHIVE_DIR / bundle).resolve()
    if str(bundle_path).startswith(str(ARCHIVE_DIR.resolve())) and bundle_path.exists():
        with bundle_path.open("rb") as bf:
            bf.seek(offset)
            data = bf.read(length)
        if len(data) == length:
            return data
    if _CONFIG.s3_bucket:
        try:
            s3 = _get_s3_client()
            key = f"{_CONFIG.s3_prefix.strip('/')}/{bundle.lstrip('/')}"
            resp = s3.get_object(
                Bucket=_CONFIG.s3_bucket,
                Key=key,
                Range=f"bytes={offset}-{offset + length - 1}",
            )
            return resp["Body"].read()
        except Exception:
            return None
    return None

# Incremental in-memory archive index cache (parses each .jsonl file only once)
_INDEX_LOCK = threading.Lock()
_PARSED_INDEX_FILES: set[str] = set()
_FRAMES_BY_CAM: dict[str, list[dict[str, Any]]] = {}
_ARCHIVE_DATES: set[str] = set()
_TOTAL_VALID_FRAMES: int = 0

# Persistent export jobs state
_EXPORT_LOCK = threading.Lock()
_EXPORT_JOBS: dict[str, dict[str, Any]] = {}


def reload_runtime(config: ModuleConfig | None = None) -> None:
    """Reload module runtime configuration and Genetec client (used by tests)."""
    global _CONFIG, _GENETEC
    _CONFIG = config or ModuleConfig.from_env()
    _GENETEC = GenetecWebSdkClient(_CONFIG)


def _sync_archive_index() -> None:
    """Incrementally parse any new index/*.jsonl files into memory (compact & bounded)."""
    global _TOTAL_VALID_FRAMES
    index_dir = ARCHIVE_DIR / "index"
    if not index_dir.exists():
        return
    import os
    max_files = int(os.getenv("EXPLORER_MAX_INDEX_FILES", "500") or "500")
    all_files = sorted(index_dir.glob("*.jsonl"))
    if max_files > 0 and len(all_files) > max_files:
        all_files = all_files[-max_files:]
    with _INDEX_LOCK:
        for path in all_files:
            if path.name in _PARSED_INDEX_FILES:
                continue
            try:
                with path.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        obs = json.loads(line)
                        if obs.get("quality") != "valid":
                            continue
                        cid = obs.get("camera_id")
                        if not cid:
                            continue
                        compact = {
                            "camera_id": cid,
                            "captured_at": obs.get("captured_at"),
                            "bundle_file": obs.get("bundle_file"),
                            "byte_offset": obs.get("byte_offset"),
                            "byte_length": obs.get("byte_length"),
                            "size_bytes": obs.get("size_bytes"),
                            "sha256": obs.get("sha256"),
                            "cf_pop": obs.get("cf_pop"),
                        }
                        _FRAMES_BY_CAM.setdefault(cid, []).append(compact)
                        ts = compact["captured_at"]
                        if ts:
                            _ARCHIVE_DATES.add(ts[:10])
                        _TOTAL_VALID_FRAMES += 1
                _PARSED_INDEX_FILES.add(path.name)
            except Exception:
                continue


def _load_archive_summary() -> dict[str, Any]:
    _sync_archive_index()
    with _INDEX_LOCK:
        cam_summary: dict[str, Any] = {}
        for cid, items in _FRAMES_BY_CAM.items():
            latest = items[-1]
            cam_summary[cid] = {
                "count": len(items),
                "latest": latest,
            }
        return {
            "total_frames": _TOTAL_VALID_FRAMES,
            "dates": sorted(_ARCHIVE_DATES, reverse=True),
            "cameras": cam_summary,
        }


def _load_camera_frames(cam_id: str, limit: int = 120, offset: int = 0) -> dict[str, Any]:
    """Return chronological slice of frames for one camera (newest `limit` by default)."""
    _sync_archive_index()
    with _INDEX_LOCK:
        all_items = list(_FRAMES_BY_CAM.get(cam_id) or [])
    total = len(all_items)
    # `all_items` is oldest -> newest. `offset` counts back from newest.
    end = max(0, total - offset)
    start = max(0, end - limit)
    window = all_items[start:end]
    return {
        "camera_id": cam_id,
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_older": start > 0,
        "frames": window,
    }


def _load_archive_entries() -> list[dict[str, Any]]:
    """Legacy helper returning newest-first entries (used by export/tests)."""
    _sync_archive_index()
    with _INDEX_LOCK:
        flat: list[dict[str, Any]] = []
        for items in _FRAMES_BY_CAM.values():
            flat.extend(items)
    flat.sort(key=lambda r: r.get("captured_at") or "", reverse=True)
    return flat


def _load_cameras() -> list[dict[str, Any]]:
    if not CAMERAS_FILE.exists():
        return []
    raw = json.loads(CAMERAS_FILE.read_text(encoding="utf-8"))
    cams: list[dict[str, Any]] = []
    for feat in raw.get("features", []):
        geom = feat.get("geometry") or {}
        coords = geom.get("coordinates") or []
        if len(coords) < 2:
            continue
        p = feat.get("properties") or {}
        href = p.get("href")
        if not href:
            continue
        cams.append(
            {
                "id": str(feat.get("id") or p.get("title", "cam")).lower().replace(" ", "_"),
                "title": p.get("title") or "Untitled camera",
                "view": p.get("view") or "",
                "direction": p.get("direction") or "",
                "region": p.get("region") or "unknown",
                "url": href,
                "lon": coords[0],
                "lat": coords[1],
            }
        )
    if GLOBAL_CAMERAS_FILE.exists():
        cams.extend(json.loads(GLOBAL_CAMERAS_FILE.read_text(encoding="utf-8")))
    return cams


def _bundle_count() -> int:
    bdir = ARCHIVE_DIR / "bundles"
    if not bdir.exists():
        return 0
    return sum(1 for _ in bdir.glob("*.bin"))


# --- Persistent Export Jobs ---

def _load_export_jobs_from_disk() -> None:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    if not EXPORT_JOBS_FILE.exists():
        return
    try:
        saved = json.loads(EXPORT_JOBS_FILE.read_text(encoding="utf-8"))
        with _EXPORT_LOCK:
            for job in saved:
                jid = job.get("id")
                if not jid:
                    continue
                # Any job that was mid-flight when server stopped is marked interrupted
                if job.get("status") not in ("done", "error"):
                    job["status"] = "error"
                    job["stage"] = "Interrupted by server restart"
                _EXPORT_JOBS[jid] = job
    except Exception:
        pass


def _save_export_jobs_to_disk() -> None:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    with _EXPORT_LOCK:
        jobs_list = sorted(
            _EXPORT_JOBS.values(),
            key=lambda j: j.get("created_at") or "",
            reverse=True,
        )
    tmp = EXPORT_JOBS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(jobs_list, indent=2), encoding="utf-8")
    tmp.replace(EXPORT_JOBS_FILE)


def _update_job(job_id: str, **fields: Any) -> None:
    with _EXPORT_LOCK:
        if job_id in _EXPORT_JOBS:
            _EXPORT_JOBS[job_id].update(fields)
    _save_export_jobs_to_disk()


def _build_mp4_clip(raw_frames: list[tuple[str, bytes]]) -> bytes | None:
    """Stitch ordered JPEG bytes into a H.264 MP4 clip via ffmpeg (degrades gracefully)."""
    ff = shutil.which("ffmpeg")
    if not ff:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            for name, payload in raw_frames:
                (tmp / name).write_bytes(payload)
            mp4_path = tmp / "clip.mp4"
            res = subprocess.run(
                [
                    ff,
                    "-y",
                    "-loglevel",
                    "error",
                    "-framerate",
                    "4",
                    "-i",
                    str(tmp / "frame_%03d.jpg"),
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(mp4_path),
                ],
                capture_output=True,
                timeout=60,
            )
            if res.returncode == 0 and mp4_path.exists():
                return mp4_path.read_bytes()
    except Exception:
        return None
    return None


def _run_export_job(job_id: str, cam: dict[str, Any], limit: int, fmt: str) -> None:
    try:
        cam_id = cam["id"]
        _update_job(job_id, status="extracting", progress=5, stage="Loading camera frame index...")
        entries = _load_camera_frames(cam_id, limit=limit, offset=0)["frames"]
        hazards_data = (
            json.loads(HAZARDS_FILE.read_text(encoding="utf-8"))
            if HAZARDS_FILE.exists()
            else {"hazards": []}
        )
        nearby_hazards = [
            h
            for h in hazards_data.get("hazards", [])
            if any(nc.get("id") == cam_id for nc in h.get("nearest_cameras", []))
        ]
        vss_data = (
            json.loads(VSS_FILE.read_text(encoding="utf-8"))
            if VSS_FILE.exists()
            else {"cameras": {}}
        )
        vss_entry = (vss_data.get("cameras") or {}).get(cam_id)

        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        out_zip = EXPORTS_DIR / f"{job_id}.zip"
        frame_rows: list[dict[str, Any]] = []
        raw_frames: list[tuple[str, bytes]] = []
        total_e = max(1, len(entries))

        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, e in enumerate(entries, start=1):
                bp = (ARCHIVE_DIR / e["bundle_file"]).resolve()
                if not str(bp).startswith(str(ARCHIVE_DIR.resolve())) or not bp.exists():
                    continue
                with bp.open("rb") as bf:
                    bf.seek(int(e["byte_offset"]))
                    raw = bf.read(int(e["byte_length"]))
                fname = f"frames/frame_{idx:03d}.jpg"
                zf.writestr(fname, raw)
                raw_frames.append((f"frame_{idx:03d}.jpg", raw))
                frame_rows.append(
                    {
                        "file": fname,
                        "captured_at": e.get("captured_at"),
                        "size_bytes": e.get("size_bytes"),
                        "sha256": e.get("sha256"),
                        "cf_pop": e.get("cf_pop"),
                    }
                )
                if idx == total_e or idx % 5 == 0:
                    pct = 10 + int((idx / total_e) * 55)
                    _update_job(
                        job_id,
                        progress=pct,
                        stage=f"Extracting frames ({idx}/{total_e})...",
                    )

            clip_included = False
            if fmt == "clearance" and raw_frames and shutil.which("ffmpeg"):
                _update_job(
                    job_id,
                    status="encoding_mp4",
                    progress=72,
                    stage=f"Stitching H.264 clip.mp4 ({len(raw_frames)} frames)...",
                )
                clip_bytes = _build_mp4_clip(raw_frames)
                if clip_bytes:
                    zf.writestr("clip.mp4", clip_bytes)
                    clip_included = True

            _update_job(
                job_id,
                status="packaging",
                progress=90,
                stage="Writing SHA-256 manifest & report.html...",
            )
            manifest = {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "source_attribution": "Transport for NSW Open Data (CC BY 4.0)",
                "export_format": fmt,
                "clearance_compatible": fmt == "clearance",
                "clip_included": clip_included,
                "camera": cam,
                "vss_summary": vss_entry,
                "nearby_hazards": nearby_hazards,
                "frames": frame_rows,
            }
            zf.writestr("evidence_manifest.json", json.dumps(manifest, indent=2))
            rows_html = "".join(
                f"<tr><td><img src='{r['file']}' width='160'/></td>"
                f"<td>{r['captured_at']}</td>"
                f"<td>{r['size_bytes']} B</td>"
                f"<td style='font-family:monospace;font-size:11px'>{r['sha256']}</td></tr>"
                for r in frame_rows
            )
            vss_html = (
                f"<p><strong>VSS Summary:</strong> {vss_entry['summary']}</p>"
                if vss_entry
                else ""
            )
            clip_html = (
                "<p><strong>Video Clip:</strong> <code>clip.mp4</code> (H.264 stitched for Genetec Clearance)</p>"
                if clip_included
                else ""
            )
            report = (
                "<!doctype html><html><head><meta charset='utf-8'>"
                f"<title>Evidence Pack — {cam['title']}</title>"
                "<style>body{font-family:system-ui,sans-serif;padding:24px;color:#0f172a}"
                "table{border-collapse:collapse;width:100%;margin-top:16px}"
                "th,td{border:1px solid #cbd5e1;padding:8px;text-align:left;vertical-align:top}</style></head><body>"
                f"<h1>Evidence Pack: {cam['title']}</h1>"
                f"<p><strong>Region:</strong> {cam['region']} | "
                f"<strong>GPS:</strong> {cam['lat']}, {cam['lon']} | "
                f"<strong>Nearby Hazards:</strong> {len(nearby_hazards)}</p>"
                f"<p><em>Source: Transport for NSW Open Data (CC BY 4.0) — SHA-256 verified unmodified source JPEGs.</em></p>"
                f"{clip_html}"
                f"{vss_html}"
                "<table><tr><th>Frame</th><th>Captured At (UTC)</th><th>Size</th><th>SHA-256</th></tr>"
                f"{rows_html}</table></body></html>"
            )
            zf.writestr("report.html", report)

        size_bytes = out_zip.stat().st_size
        _update_job(
            job_id,
            status="done",
            progress=100,
            stage=f"Ready ({len(frame_rows)} frames, {size_bytes / 1024 / 1024:.2f} MB)",
            frame_count=len(frame_rows),
            clip_included=clip_included,
            size_bytes=size_bytes,
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
    except Exception as exc:
        _update_job(job_id, status="error", stage=f"Export failed: {exc}", error=str(exc))


def _start_export_job(cam: dict[str, Any], limit: int, fmt: str) -> dict[str, Any]:
    job_id = uuid.uuid4().hex[:12]
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in cam["id"])[:36]
    prefix = "clearance_evidence" if fmt == "clearance" else "evidence"
    job = {
        "id": job_id,
        "camera_id": cam["id"],
        "camera_title": cam["title"],
        "format": fmt,
        "limit": limit,
        "filename": f"{prefix}_{safe_id}_{job_id}.zip",
        "status": "queued",
        "progress": 0,
        "stage": "Queued...",
        "size_bytes": 0,
        "frame_count": 0,
        "clip_included": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "download_url": f"/api/exports/download?id={job_id}",
    }
    with _EXPORT_LOCK:
        _EXPORT_JOBS[job_id] = job
    _save_export_jobs_to_disk()
    threading.Thread(target=_run_export_job, args=(job_id, cam, limit, fmt), daemon=True).start()
    return job


def _run_exif_export_job(job_id: str, cam: dict[str, Any], out_dir: Path) -> None:
    try:
        _update_job(job_id, status="extracting", progress=2, stage="Loading archived frame index...")
        _sync_archive_index()
        with _INDEX_LOCK:
            entries = list(_FRAMES_BY_CAM.get(cam["id"]) or [])
        if not entries:
            _update_job(
                job_id,
                status="done",
                progress=100,
                stage="No archived frames found for this camera.",
                frame_count=0,
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            return

        def _on_prog(done: int, total: int, fname: str) -> None:
            pct = max(3, min(99, int((done / max(1, total)) * 98)))
            _update_job(
                job_id,
                status="extracting",
                progress=pct,
                stage=f"Exporting EXIF frames ({done}/{total}) · {fname}",
                frame_count=done,
            )

        res = export_camera_frames_to_dir(
            cam=cam,
            entries=entries,
            archive_dir=ARCHIVE_DIR,
            output_dir=out_dir,
            on_progress=_on_prog,
        )
        _update_job(
            job_id,
            status="done",
            progress=100,
            stage=f"Exported {res['exported']} EXIF JPEGs to {res['output_dir']}",
            frame_count=res["exported"],
            output_dir=res["output_dir"],
            sample_files=res.get("sample_files") or [],
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
    except Exception as exc:
        _update_job(job_id, status="error", stage=f"Export failed: {exc}", error=str(exc))


def _start_exif_export_job(cam: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "camera_id": cam["id"],
        "camera_title": cam["title"],
        "format": "exif_frames",
        "limit": 0,
        "filename": str(out_dir),
        "output_dir": str(out_dir),
        "status": "queued",
        "progress": 0,
        "stage": "Queued...",
        "size_bytes": 0,
        "frame_count": 0,
        "clip_included": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "download_url": "",
    }
    with _EXPORT_LOCK:
        _EXPORT_JOBS[job_id] = job
    _save_export_jobs_to_disk()
    threading.Thread(target=_run_exif_export_job, args=(job_id, cam, out_dir), daemon=True).start()
    return job


def _pick_folder_dialog(initial_dir: str) -> str | None:
    """Open a native folder picker dialog in an isolated subprocess."""
    script = (
        "import sys, tkinter as tk; from tkinter import filedialog; "
        "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True); "
        "p = filedialog.askdirectory(initialdir=sys.argv[1], title='Select export folder for archived frames'); "
        "root.destroy(); print(p or '', end='')"
    )
    init = Path(initial_dir) if initial_dir else (ROOT / "exports")
    if not init.exists():
        init = ROOT / "exports"
        init.mkdir(parents=True, exist_ok=True)
    try:
        res = subprocess.run(
            [sys.executable, "-c", script, str(init)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        chosen = (res.stdout or "").strip()
        return chosen or None
    except Exception:
        return None


_load_export_jobs_from_disk()


class ExplorerHandler(BaseHTTPRequestHandler):
    def _send_security_headers(self) -> None:
        self.send_header(
            "Content-Security-Policy",
            f"frame-ancestors {_CONFIG.frame_ancestors}",
        )

    def _current_user(self) -> dict[str, Any] | None:
        return _AUTH.get_session_user(self.headers.get("Cookie"))

    def _check_auth(self, parsed: Any) -> bool:
        path = parsed.path
        if path in ("/healthz", "/api/auth/login", "/api/auth/logout", "/api/auth/me"):
            return True
        # Static HTML/CSS/JS shell is served so the browser can render the login modal
        if not path.startswith("/api/"):
            return True

        token = _CONFIG.api_token
        if token:
            auth = self.headers.get("Authorization", "")
            if auth == f"Bearer {token}":
                return True
            qs = parse_qs(parsed.query)
            if (qs.get("token") or [""])[0] == token:
                return True

        if _CONFIG.auth_enabled:
            user = self._current_user()
            if user is not None:
                return True
            self._send_json({"error": "unauthorized"}, status=401)
            return False

        if token:
            self._send_json({"error": "unauthorized"}, status=401)
            return False
        return True

    def _require_admin(self) -> dict[str, Any] | None:
        user = self._current_user()
        if not user:
            self._send_json({"ok": False, "error": "unauthorized"}, status=401)
            return None
        if user.get("role") != "admin":
            self._send_json({"ok": False, "error": "forbidden"}, status=403)
            return None
        return user

    def _send_json(
        self,
        payload: Any,
        status: int = 200,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self._send_security_headers()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            pass

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if not self._check_auth(parsed):
            return
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/healthz":
            self._send_json(
                {
                    "status": "ok",
                    "bundles": _bundle_count(),
                    "cameras": len(_load_cameras()),
                    "genetec": _GENETEC.status(),
                    "s3_sync_configured": bool(_CONFIG.s3_bucket),
                }
            )
            return

        if path == "/api/auth/me":
            user = self._current_user()
            self._send_json(
                {
                    "auth_enabled": _CONFIG.auth_enabled,
                    "authenticated": user is not None or not _CONFIG.auth_enabled,
                    "user": user,
                }
            )
            return

        if path == "/api/admin/users":
            admin = self._require_admin()
            if not admin:
                return
            self._send_json({"ok": True, "users": _AUTH.list_users()})
            return

        if path == "/api/genetec/status":
            self._send_json(_GENETEC.status())
            return

        if path == "/api/cameras":
            self._send_json({"cameras": _load_cameras()})
            return

        if path == "/api/archive/summary":
            self._send_json(_load_archive_summary())
            return

        if path == "/api/camera/frames":
            cam_id = (qs.get("cam_id") or [""])[0]
            try:
                limit = max(1, min(500, int((qs.get("limit") or ["120"])[0])))
                offset = max(0, int((qs.get("offset") or ["0"])[0]))
            except ValueError:
                self._send_json({"error": "invalid limit/offset"}, status=400)
                return
            self._send_json(_load_camera_frames(cam_id, limit=limit, offset=offset))
            return

        if path == "/api/archive":
            self._send_json({"entries": _load_archive_entries()})
            return

        if path == "/api/auth/login":
            username = str(body.get("username") or "")
            password = str(body.get("password") or "")
            auth_res = _AUTH.authenticate(username, password)
            if not auth_res:
                self._send_json({"ok": False, "error": "Invalid username or password"}, status=401)
                return
            token, user = auth_res
            cookie_val = f"{SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800"
            self._send_json({"ok": True, "user": user}, extra_headers={"Set-Cookie": cookie_val})
            return

        if path == "/api/auth/logout":
            _AUTH.logout(self.headers.get("Cookie"))
            clear_cookie = f"{SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            self._send_json({"ok": True}, extra_headers={"Set-Cookie": clear_cookie})
            return

        if path == "/api/admin/users/create":
            admin = self._require_admin()
            if not admin:
                return
            try:
                user = _AUTH.create_user(
                    username=str(body.get("username") or ""),
                    password=str(body.get("password") or ""),
                    role=str(body.get("role") or "user"),
                )
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            self._send_json({"ok": True, "user": user}, status=201)
            return

        if path == "/api/admin/users/update":
            admin = self._require_admin()
            if not admin:
                return
            try:
                user = _AUTH.update_user(
                    username=str(body.get("username") or ""),
                    password=str(body.get("password") or "") or None,
                    role=body.get("role"),
                    active=body.get("active"),
                    acting_admin=admin["username"],
                )
            except KeyError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
                return
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            self._send_json({"ok": True, "user": user})
            return

        if path == "/api/admin/users/delete":
            admin = self._require_admin()
            if not admin:
                return
            try:
                _AUTH.delete_user(
                    username=str(body.get("username") or ""),
                    acting_admin=admin["username"],
                )
            except KeyError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
                return
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            self._send_json({"ok": True})
            return

        if path == "/api/exports":
            with _EXPORT_LOCK:
                jobs = sorted(
                    _EXPORT_JOBS.values(),
                    key=lambda j: j.get("created_at") or "",
                    reverse=True,
                )
            self._send_json({"jobs": jobs})
            return

        if path == "/api/exports/download":
            job_id = (qs.get("id") or [""])[0]
            with _EXPORT_LOCK:
                job = _EXPORT_JOBS.get(job_id)
            zip_path = (EXPORTS_DIR / f"{job_id}.zip").resolve()
            if (
                not job
                or not str(zip_path).startswith(str(EXPORTS_DIR.resolve()))
                or not zip_path.exists()
            ):
                self.send_error(404, "export not found")
                return
            data = zip_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{job["filename"]}"')
            self.send_header("Content-Length", str(len(data)))
            self._send_security_headers()
            self.end_headers()
            try:
                self.wfile.write(data)
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                pass
            return

        if path == "/api/maritime":
            items = (
                json.loads(MARITIME_FILE.read_text(encoding="utf-8"))
                if MARITIME_FILE.exists()
                else []
            )
            self._send_json({"maritime": items})
            return

        if path == "/api/hazards":
            payload = (
                json.loads(HAZARDS_FILE.read_text(encoding="utf-8"))
                if HAZARDS_FILE.exists()
                else {"counts": {}, "hazards": []}
            )
            self._send_json(payload)
            return

        if path == "/api/carparks":
            payload = (
                json.loads(CARPARKS_FILE.read_text(encoding="utf-8"))
                if CARPARKS_FILE.exists()
                else {"count": 0, "carparks": []}
            )
            self._send_json(payload)
            return

        if path == "/api/vss":
            payload = (
                json.loads(VSS_FILE.read_text(encoding="utf-8"))
                if VSS_FILE.exists()
                else {"cameras": {}}
            )
            self._send_json(payload)
            return

        if path == "/api/freight":
            payload = (
                json.loads(FREIGHT_FILE.read_text(encoding="utf-8"))
                if FREIGHT_FILE.exists()
                else {}
            )
            self._send_json(payload)
            return

        if path == "/api/export":
            self._handle_export_sync(qs)
            return

        if path == "/api/frame":
            bundle = (qs.get("bundle") or [""])[0]
            try:
                offset = int((qs.get("offset") or ["0"])[0])
                length = int((qs.get("length") or ["0"])[0])
            except ValueError:
                self.send_error(400, "invalid offset/length")
                return
            data = _read_frame_bytes(bundle, offset, length)
            if not data:
                self.send_error(404, "bundle not found")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self._send_security_headers()
            self.end_headers()
            try:
                self.wfile.write(data)
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                pass
            return

        if path in ("/", "/index.html"):
            target = WEB_DIR / "index.html"
        else:
            target = (WEB_DIR / path.lstrip("/")).resolve()
            if not str(target).startswith(str(WEB_DIR.resolve())):
                self.send_error(403)
                return

        if not target.exists() or not target.is_file():
            self.send_error(404)
            return

        ctype, _ = mimetypes.guess_type(str(target))
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if not self._check_auth(parsed):
            return
        path = parsed.path

        try:
            body = self._read_json_body()
        except Exception:
            self._send_json({"ok": False, "error": "invalid JSON body"}, status=400)
            return

        if path == "/api/auth/login":
            username = str(body.get("username") or "")
            password = str(body.get("password") or "")
            auth_res = _AUTH.authenticate(username, password)
            if not auth_res:
                self._send_json({"ok": False, "error": "Invalid username or password"}, status=401)
                return
            token, user = auth_res
            cookie_val = f"{SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800"
            self._send_json({"ok": True, "user": user}, extra_headers={"Set-Cookie": cookie_val})
            return

        if path == "/api/auth/logout":
            _AUTH.logout(self.headers.get("Cookie"))
            clear_cookie = f"{SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            self._send_json({"ok": True}, extra_headers={"Set-Cookie": clear_cookie})
            return

        if path == "/api/admin/users/create":
            admin = self._require_admin()
            if not admin:
                return
            try:
                user = _AUTH.create_user(
                    username=str(body.get("username") or ""),
                    password=str(body.get("password") or ""),
                    role=str(body.get("role") or "user"),
                )
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            self._send_json({"ok": True, "user": user}, status=201)
            return

        if path == "/api/admin/users/update":
            admin = self._require_admin()
            if not admin:
                return
            try:
                user = _AUTH.update_user(
                    username=str(body.get("username") or ""),
                    password=str(body.get("password") or "") or None,
                    role=body.get("role"),
                    active=body.get("active"),
                    acting_admin=admin["username"],
                )
            except KeyError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
                return
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            self._send_json({"ok": True, "user": user})
            return

        if path == "/api/admin/users/delete":
            admin = self._require_admin()
            if not admin:
                return
            try:
                _AUTH.delete_user(
                    username=str(body.get("username") or ""),
                    acting_admin=admin["username"],
                )
            except KeyError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=404)
                return
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
                return
            self._send_json({"ok": True})
            return

        if path == "/api/exports":
            cam_id = str(body.get("cam_id") or "")
            fmt = str(body.get("format") or "clearance").lower()
            try:
                limit = max(1, min(500, int(body.get("limit") or 30)))
            except ValueError:
                limit = 30
            cam = next((c for c in _load_cameras() if c["id"] == cam_id), None)
            if not cam:
                self._send_json({"ok": False, "error": "camera not found"}, status=404)
                return
            job = _start_export_job(cam, limit=limit, fmt=fmt)
            self._send_json({"ok": True, "job": job}, status=202)
            return

        if path == "/api/pick-folder":
            initial = str(body.get("initial_dir") or (ROOT / "exports"))
            selected = _pick_folder_dialog(initial)
            if selected:
                self._send_json({"ok": True, "path": selected})
            else:
                self._send_json({"ok": False, "cancelled": True})
            return

        if path == "/api/export-frames":
            cam_id = str(body.get("camera_id") or "").strip()
            if not cam_id:
                self._send_json({"ok": False, "error": "camera_id is required"}, status=400)
                return
            cam = next((c for c in _load_cameras() if c["id"] == cam_id), None)
            if not cam:
                self._send_json({"ok": False, "error": "camera not found"}, status=404)
                return
            raw_out = str(body.get("output_dir") or "").strip()
            out_dir = (
                Path(raw_out)
                if raw_out
                else (ROOT / "exports" / sanitize_location(str(cam.get("title") or cam_id)))
            )
            job = _start_exif_export_job(cam, out_dir=out_dir)
            self._send_json({"ok": True, "job": job}, status=202)
            return

        if path == "/api/genetec/bookmark":
            cam_id = str(body.get("camera_id") or "")
            cam_guid = str(
                body.get("camera_guid")
                or _GENETEC.resolve_camera_guid(cam_id)
                or cam_id
                or "00000000-0000-0000-0000-000000000000"
            )
            ts = str(body.get("timestamp") or datetime.now(timezone.utc).isoformat())
            msg = str(body.get("message") or f"NSW Corridor Bookmark ({cam_id})")
            if not _GENETEC.is_configured:
                self._send_json(
                    {
                        "ok": False,
                        "mode": "standalone",
                        "message": "Genetec Web SDK is not enabled (set GENETEC_ENABLED=1 & GENETEC_BASE_URL)",
                    }
                )
                return
            res = _GENETEC.create_bookmark(
                camera_guid=cam_guid,
                timestamp_utc=ts,
                text=msg,
                metadata={
                    "camera_id": cam_id,
                    "sha256": body.get("sha256") or "",
                    "source": "nsw-cam-archive",
                },
            )
            self._send_json(res)
            return

        if path == "/api/genetec/test-event":
            if not _GENETEC.is_configured:
                self._send_json(
                    {
                        "ok": False,
                        "mode": "standalone",
                        "message": "Genetec Web SDK is not enabled (set GENETEC_ENABLED=1 & GENETEC_BASE_URL)",
                    }
                )
                return
            event_id = int(body.get("event_id") or 1001)
            source_guid = str(
                body.get("source_guid") or "00000000-0000-0000-0000-000000000001"
            )
            msg = str(body.get("message") or "NSW Corridor Intelligence test event")
            res = _GENETEC.raise_custom_event(
                event_id=event_id,
                source_guid=source_guid,
                message=msg,
                payload={"source": "nsw-cam-archive", "test": True},
            )
            self._send_json(res)
            return

        self._send_json({"error": "not found"}, status=404)

    def _handle_export_sync(self, qs: dict[str, list[str]]) -> None:
        """Synchronous export endpoint (kept for direct CLI/test downloads)."""
        cam_id = (qs.get("cam_id") or [""])[0]
        fmt = (qs.get("format") or ["standard"])[0].lower()
        try:
            limit = max(1, min(100, int((qs.get("limit") or ["20"])[0])))
        except ValueError:
            limit = 20
        cam = next((c for c in _load_cameras() if c["id"] == cam_id), None)
        if not cam:
            self.send_error(404, "camera not found")
            return
        job_id = f"sync_{uuid.uuid4().hex[:8]}"
        _EXPORT_JOBS[job_id] = {
            "id": job_id,
            "camera_id": cam_id,
            "camera_title": cam["title"],
            "format": fmt,
            "limit": limit,
            "filename": f"{'clearance_evidence' if fmt == 'clearance' else 'evidence'}_{cam_id[:36]}.zip",
            "status": "queued",
            "progress": 0,
            "stage": "Queued",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _run_export_job(job_id, cam, limit=limit, fmt=fmt)
        zip_path = EXPORTS_DIR / f"{job_id}.zip"
        if not zip_path.exists():
            self.send_error(500, "export failed")
            return
        data = zip_path.read_bytes()
        with _EXPORT_LOCK:
            _EXPORT_JOBS.pop(job_id, None)
        try:
            zip_path.unlink(missing_ok=True)
        except Exception:
            pass
        _save_export_jobs_to_disk()
        safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in cam_id)[:40]
        prefix = "clearance_evidence" if fmt == "clearance" else "evidence"
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{prefix}_{safe_id}.zip"')
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers()
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format: str, *args: Any) -> None:
        pass


def main(host: str | None = None, port: int | None = None) -> None:
    cfg = _CONFIG
    bind_host = host or cfg.host
    bind_port = port or cfg.port
    # Warm the incremental archive cache in background so port binds immediately
    threading.Thread(target=_sync_archive_index, daemon=True).start()
    server = ThreadingHTTPServer((bind_host, bind_port), ExplorerHandler)
    print(f"NSW Traffic Camera Explorer running at http://{bind_host}:{bind_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
