"""Rate-limited NSW traffic camera collector."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nsw_cam_archive.storage import ArchiveStore
from nsw_cam_archive.validator import validate_jpeg_response

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "image/jpeg,*/*",
}


def load_cameras(path: str | Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("camera manifest must be a JSON list")
    return data


def fetch_url(url: str, timeout: float = 15.0) -> tuple[int, str | None, bytes, dict[str, str]]:
    req = urllib.request.Request(url, headers=DEFAULT_HEADERS, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, headers.get("content-type"), body, headers
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp else b""
        headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return exc.code, headers.get("content-type"), body, headers
    except Exception as exc:
        return 0, None, str(exc).encode("utf-8", errors="replace"), {}


def collect_once(
    cameras: list[dict[str, Any]],
    store: ArchiveStore,
    rps: float = 2.0,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Run one rate-limited pass over all cameras and persist results."""
    min_interval = 1.0 / rps if rps > 0 else 0.0
    observations: list[dict[str, Any]] = []
    payloads: dict[str, bytes] = {}
    counts: Counter[str] = Counter()

    for idx, cam in enumerate(cameras):
        t0 = time.monotonic()
        cam_id = cam["id"]
        url = cam["url"]
        captured_at = datetime.now(timezone.utc).isoformat()

        status, content_type, body, headers = fetch_url(url, timeout=timeout)
        res = validate_jpeg_response(status, content_type, body)
        counts[res.quality] += 1

        obs: dict[str, Any] = {
            "camera_id": cam_id,
            "region": cam.get("region", "unknown"),
            "url": url,
            "captured_at": captured_at,
            "status_code": status,
            "content_type": content_type,
            "cf_pop": headers.get("x-amz-cf-pop"),
            "quality": res.quality,
            "reason": res.reason,
            "size_bytes": res.size_bytes,
            "sha256": res.sha256,
            "width": res.width,
            "height": res.height,
        }
        observations.append(obs)
        if res.ok:
            payloads[cam_id] = body

        if idx + 1 < len(cameras) and min_interval > 0:
            elapsed = time.monotonic() - t0
            sleep_for = min_interval - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)

    write_info = store.write_pass(observations, payloads)
    return {
        "total": len(cameras),
        "quality_counts": dict(counts),
        **write_info,
    }
