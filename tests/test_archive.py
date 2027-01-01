"""Tests for JPEG validation, bundle storage, and SHA-256 verification."""

from __future__ import annotations

from pathlib import Path

from nsw_cam_archive.storage import ArchiveStore, verify_archive
from nsw_cam_archive.validator import validate_jpeg_response

FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\xff\xd9"


def test_validate_accepts_valid_jpeg() -> None:
    res = validate_jpeg_response(200, "image/jpeg", FAKE_JPEG)
    assert res.ok is True
    assert res.quality == "valid"
    assert res.sha256 is not None
    assert res.size_bytes == len(FAKE_JPEG)


def test_validate_rejects_cloudfront_html_200() -> None:
    html = b"<html><body>Page not found</body></html>"
    res = validate_jpeg_response(200, "text/html", html)
    assert res.ok is False
    assert res.quality == "corrupt"
    assert "content-type" in (res.reason or "")


def test_validate_rejects_truncated_jpeg() -> None:
    res = validate_jpeg_response(200, "image/jpeg", b"\xff\xd8\xff\xe0broken")
    assert res.ok is False
    assert res.quality == "corrupt"


def test_validate_rejects_http_error() -> None:
    res = validate_jpeg_response(404, "text/plain", b"not found")
    assert res.ok is False
    assert res.quality == "http_error"


def test_archive_write_and_verify_roundtrip(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path, worker_id="test")
    res = validate_jpeg_response(200, "image/jpeg", FAKE_JPEG)
    observations = [
        {
            "camera_id": "5_ways_miranda",
            "quality": res.quality,
            "sha256": res.sha256,
            "size_bytes": res.size_bytes,
        },
        {
            "camera_id": "bad_cam",
            "quality": "corrupt",
            "sha256": None,
            "size_bytes": 100,
        },
    ]
    info = store.write_pass(observations, {"5_ways_miranda": FAKE_JPEG})
    assert info["bytes_bundled"] == len(FAKE_JPEG)
    assert info["bundle_file"] is not None

    verify = verify_archive(tmp_path)
    assert verify["all_intact"] is True
    assert verify["checked"] == 1
    assert verify["failures"] == []


def test_verify_detects_corrupted_bundle(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path, worker_id="test")
    res = validate_jpeg_response(200, "image/jpeg", FAKE_JPEG)
    observations = [
        {
            "camera_id": "cam1",
            "quality": res.quality,
            "sha256": res.sha256,
            "size_bytes": res.size_bytes,
        }
    ]
    info = store.write_pass(observations, {"cam1": FAKE_JPEG})
    bundle_path = tmp_path / info["bundle_file"]
    bundle_path.write_bytes(b"\x00" * len(FAKE_JPEG))

    verify = verify_archive(tmp_path)
    assert verify["all_intact"] is False
    assert len(verify["failures"]) == 1
