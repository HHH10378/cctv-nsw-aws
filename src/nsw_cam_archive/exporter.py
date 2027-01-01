"""Export archived camera frames as individual JPEGs with full EXIF metadata."""

from __future__ import annotations

import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import piexif
import piexif.helper

_COMPASS_BEARINGS: dict[str, float] = {
    "N": 0.0,
    "NNE": 22.5,
    "NE": 45.0,
    "ENE": 67.5,
    "E": 90.0,
    "ESE": 112.5,
    "SE": 135.0,
    "SSE": 157.5,
    "S": 180.0,
    "SSW": 202.5,
    "SW": 225.0,
    "WSW": 247.5,
    "W": 270.0,
    "WNW": 292.5,
    "NW": 315.0,
    "NNW": 337.5,
}


def sanitize_location(name: str) -> str:
    """Turn a camera title/location into a clean filesystem-safe token."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (name or "camera").strip())
    cleaned = cleaned.strip("_")
    return cleaned or "camera"


def _parse_timestamps(iso_ts: str) -> tuple[datetime, datetime]:
    """Return (local_dt, utc_dt) parsed from an ISO-8601 timestamp string."""
    raw = (iso_ts or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except ValueError:
        dt = datetime.now(timezone.utc)
    utc_dt = dt.astimezone(timezone.utc)
    local_dt = dt.astimezone()
    return local_dt, utc_dt


def _format_utc_offset(dt: datetime) -> str:
    offset = dt.utcoffset()
    if offset is None:
        return "+00:00"
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    total_minutes = abs(total_minutes)
    hours, minutes = divmod(total_minutes, 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def _deg_to_dms_rational(
    deg: float,
) -> tuple[tuple[int, int], tuple[int, int], tuple[int, int]]:
    """Convert decimal degrees to EXIF DMS rational tuples."""
    abs_deg = abs(float(deg))
    d = int(abs_deg)
    rem_min = (abs_deg - d) * 60.0
    m = int(rem_min)
    sec = round((rem_min - m) * 60.0 * 100)
    if sec >= 6000:
        sec -= 6000
        m += 1
    if m >= 60:
        m -= 60
        d += 1
    return ((d, 1), (m, 1), (sec, 100))


def _direction_to_bearing(direction: str) -> float | None:
    if not direction:
        return None
    token = direction.strip().upper().split()[0]
    return _COMPASS_BEARINGS.get(token)


def build_frame_filename(location: str, captured_at: str) -> str:
    """Build `<location>_<yyyymmddHHMMSS>.jpg` using local capture time."""
    local_dt, _ = _parse_timestamps(captured_at)
    slug = sanitize_location(location)
    stamp = local_dt.strftime("%Y%m%d%H%M%S")
    return f"{slug}_{stamp}.jpg"


def embed_exif(jpeg_bytes: bytes, cam: dict[str, Any], entry: dict[str, Any]) -> bytes:
    """Losslessly embed camera and capture metadata into JPEG EXIF headers."""
    local_dt, utc_dt = _parse_timestamps(str(entry.get("captured_at") or ""))
    exif_dt_str = local_dt.strftime("%Y:%m:%d %H:%M:%S")
    offset_str = _format_utc_offset(local_dt)

    title = str(cam.get("title") or "Untitled camera")
    view = str(cam.get("view") or "")
    region = str(cam.get("region") or entry.get("region") or "unknown")
    direction = str(cam.get("direction") or "")
    cam_id = str(cam.get("id") or entry.get("camera_id") or "")

    description = f"{title} - {view}" if view else title

    metadata = {
        "camera_id": cam_id,
        "title": title,
        "view": view,
        "region": region,
        "direction": direction,
        "lat": cam.get("lat"),
        "lon": cam.get("lon"),
        "captured_at": entry.get("captured_at"),
        "captured_at_local": local_dt.isoformat(),
        "size_bytes": entry.get("size_bytes"),
        "width": entry.get("width"),
        "height": entry.get("height"),
        "sha256": entry.get("sha256"),
        "cf_pop": entry.get("cf_pop"),
        "bundle_file": entry.get("bundle_file"),
        "url": cam.get("url") or entry.get("url"),
        "source": "Transport for NSW Open Data (CC BY 4.0)",
    }

    zeroth_ifd: dict[int, Any] = {
        piexif.ImageIFD.ImageDescription: description.encode("utf-8"),
        piexif.ImageIFD.Make: b"Transport for NSW",
        piexif.ImageIFD.Model: f"{region} ({cam_id})".encode("utf-8"),
        piexif.ImageIFD.Software: b"nsw-cam-archive",
        piexif.ImageIFD.DateTime: exif_dt_str.encode("ascii"),
        piexif.ImageIFD.Artist: b"Transport for NSW Open Data",
        piexif.ImageIFD.Copyright: b"Transport for NSW Open Data (CC BY 4.0)",
    }

    exif_ifd: dict[int, Any] = {
        piexif.ExifIFD.DateTimeOriginal: exif_dt_str.encode("ascii"),
        piexif.ExifIFD.DateTimeDigitized: exif_dt_str.encode("ascii"),
        piexif.ExifIFD.OffsetTime: offset_str.encode("ascii"),
        piexif.ExifIFD.OffsetTimeOriginal: offset_str.encode("ascii"),
        piexif.ExifIFD.OffsetTimeDigitized: offset_str.encode("ascii"),
        piexif.ExifIFD.UserComment: piexif.helper.UserComment.dump(
            json.dumps(metadata, ensure_ascii=False), encoding="unicode"
        ),
    }

    gps_ifd: dict[int, Any] = {}
    lat = cam.get("lat")
    lon = cam.get("lon")
    if lat is not None and lon is not None:
        lat_f = float(lat)
        lon_f = float(lon)
        gps_ifd[piexif.GPSIFD.GPSVersionID] = (2, 3, 0, 0)
        gps_ifd[piexif.GPSIFD.GPSLatitudeRef] = b"N" if lat_f >= 0 else b"S"
        gps_ifd[piexif.GPSIFD.GPSLatitude] = _deg_to_dms_rational(lat_f)
        gps_ifd[piexif.GPSIFD.GPSLongitudeRef] = b"E" if lon_f >= 0 else b"W"
        gps_ifd[piexif.GPSIFD.GPSLongitude] = _deg_to_dms_rational(lon_f)
        gps_ifd[piexif.GPSIFD.GPSDateStamp] = utc_dt.strftime("%Y:%m:%d").encode("ascii")
        gps_ifd[piexif.GPSIFD.GPSTimeStamp] = (
            (utc_dt.hour, 1),
            (utc_dt.minute, 1),
            (utc_dt.second, 1),
        )
        bearing = _direction_to_bearing(direction)
        if bearing is not None:
            gps_ifd[piexif.GPSIFD.GPSImgDirectionRef] = b"T"
            gps_ifd[piexif.GPSIFD.GPSImgDirection] = (int(round(bearing * 100)), 100)

    exif_dict: dict[str, Any] = {
        "0th": zeroth_ifd,
        "Exif": exif_ifd,
        "GPS": gps_ifd,
        "1st": {},
        "thumbnail": None,
    }
    exif_bytes = piexif.dump(exif_dict)
    out_buf = io.BytesIO()
    piexif.insert(exif_bytes, jpeg_bytes, out_buf)
    return out_buf.getvalue()


def export_camera_frames_to_dir(
    cam: dict[str, Any],
    entries: list[dict[str, Any]],
    archive_dir: Path,
    output_dir: Path,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Export all archived frames for a camera as individual EXIF-tagged JPEGs."""
    out_path = Path(output_dir).expanduser().resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    archive_root = Path(archive_dir).resolve()

    ordered = sorted(entries, key=lambda e: str(e.get("captured_at") or ""))
    total = len(ordered)
    location = str(cam.get("title") or cam.get("id") or "camera")

    exported = 0
    skipped = 0
    sample_files: list[str] = []
    used_names: dict[str, int] = {}

    for idx, entry in enumerate(ordered, start=1):
        bundle_rel = entry.get("bundle_file")
        if not bundle_rel:
            skipped += 1
            continue
        bundle_path = (archive_root / str(bundle_rel)).resolve()
        if not str(bundle_path).startswith(str(archive_root)) or not bundle_path.exists():
            skipped += 1
            continue

        offset = int(entry.get("byte_offset", 0))
        length = int(entry.get("byte_length", 0))
        if length <= 0:
            skipped += 1
            continue

        with bundle_path.open("rb") as bf:
            bf.seek(offset)
            raw_jpeg = bf.read(length)
        if len(raw_jpeg) != length:
            skipped += 1
            continue

        tagged_jpeg = embed_exif(raw_jpeg, cam, entry)

        base_name = build_frame_filename(location, str(entry.get("captured_at") or ""))
        if base_name in used_names:
            used_names[base_name] += 1
            stem = base_name[:-4]
            fname = f"{stem}_{used_names[base_name]:02d}.jpg"
        else:
            used_names[base_name] = 0
            fname = base_name

        dest_file = out_path / fname
        dest_file.write_bytes(tagged_jpeg)
        exported += 1
        if len(sample_files) < 5:
            sample_files.append(fname)
        if on_progress and (idx == total or idx % 10 == 0):
            on_progress(idx, total, fname)

    return {
        "ok": True,
        "camera_id": cam.get("id"),
        "title": cam.get("title"),
        "output_dir": str(out_path),
        "total_entries": len(ordered),
        "exported": exported,
        "skipped": skipped,
        "sample_files": sample_files,
    }
