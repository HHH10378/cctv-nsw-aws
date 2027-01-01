"""Tests for individual frame EXIF export."""

from __future__ import annotations

import io
import json
from pathlib import Path

import piexif
import piexif.helper
from PIL import Image

from nsw_cam_archive.exporter import (
    build_frame_filename,
    embed_exif,
    export_camera_frames_to_dir,
    sanitize_location,
)


def _make_sample_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=(30, 60, 90)).save(buf, format="JPEG")
    return buf.getvalue()


def test_sanitize_location_and_filename() -> None:
    assert sanitize_location("Erskine Street (Sydney)") == "Erskine_Street_Sydney"
    fname = build_frame_filename("Erskine Street (Sydney)", "2027-01-01T08:47:41+11:00")
    assert fname.startswith("Erskine_Street_Sydney_")
    assert fname.endswith(".jpg")
    # yyyymmddHHMMSS = 14 digits
    stamp = fname[len("Erskine_Street_Sydney_") : -4]
    assert len(stamp) == 14 and stamp.isdigit()


def test_embed_exif_and_export_dir(tmp_path: Path) -> None:
    raw_jpg = _make_sample_jpeg()
    archive_dir = tmp_path / "archive"
    bundle_dir = archive_dir / "bundles"
    bundle_dir.mkdir(parents=True)
    bundle_file = bundle_dir / "test.bin"
    bundle_file.write_bytes(raw_jpg)

    cam = {
        "id": "46fa631a-5fa9-4ca2-9f59-a2e9f7b3f992",
        "title": "Erskine Street (Sydney)",
        "view": "Erskine Street at York Street looking west towards Barangaroo.",
        "region": "SYD_MET",
        "direction": "W",
        "lat": -33.86658,
        "lon": 151.20578,
        "url": "https://example.com/cam.jpg",
    }
    entry = {
        "camera_id": cam["id"],
        "captured_at": "2026-12-31T21:47:41+00:00",
        "bundle_file": "bundles/test.bin",
        "byte_offset": 0,
        "byte_length": len(raw_jpg),
        "size_bytes": len(raw_jpg),
        "sha256": "abc123",
        "cf_pop": "SYD3-P3",
    }

    out_dir = tmp_path / "out"
    res = export_camera_frames_to_dir(cam, [entry], archive_dir, out_dir)
    assert res["ok"] is True
    assert res["exported"] == 1
    assert res["skipped"] == 0

    exported_files = list(out_dir.glob("*.jpg"))
    assert len(exported_files) == 1
    exif_dict = piexif.load(str(exported_files[0]))
    assert exif_dict["GPS"][piexif.GPSIFD.GPSLatitudeRef] == b"S"
    assert exif_dict["GPS"][piexif.GPSIFD.GPSLongitudeRef] == b"E"
    assert exif_dict["GPS"][piexif.GPSIFD.GPSImgDirection] == (27000, 100)
    comment = json.loads(
        piexif.helper.UserComment.load(exif_dict["Exif"][piexif.ExifIFD.UserComment])
    )
    assert comment["camera_id"] == cam["id"]
    assert comment["sha256"] == "abc123"
    assert comment["cf_pop"] == "SYD3-P3"
