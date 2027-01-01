"""CLI for nsw-cam-archive."""

from __future__ import annotations

import argparse
import json
import sys

from pathlib import Path

from nsw_cam_archive.collector import collect_once, load_cameras
from nsw_cam_archive.exporter import export_camera_frames_to_dir, sanitize_location
from nsw_cam_archive.storage import ArchiveStore, verify_archive
from nsw_cam_archive.web import _load_archive_entries, _load_cameras


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nsw-cam-archive")
    sub = parser.add_subparsers(dest="command", required=True)

    collect = sub.add_parser("collect", help="Fetch cameras and store validated JPEGs")
    collect.add_argument("--cameras", required=True, help="Path to camera JSON manifest")
    collect.add_argument("--archive", required=True, help="Local archive directory")
    collect.add_argument("--once", action="store_true", help="Run a single pass and exit")
    collect.add_argument("--rps", type=float, default=2.0, help="Max requests per second")
    collect.add_argument("--s3-bucket", default=None, help="Optional S3 bucket for upload")
    collect.add_argument("--s3-prefix", default="archive", help="S3 key prefix")
    collect.add_argument("--worker-id", default=None, help="Worker identifier tag")

    verify = sub.add_parser("verify", help="Verify byte-range SHA-256 integrity of archive")
    verify.add_argument("--archive", required=True, help="Local archive directory")
    verify.add_argument("--latest", action="store_true", help="Only verify the most recent pass")

    exp = sub.add_parser(
        "export-frames",
        help="Export all archived frames for a camera as individual EXIF-tagged JPEGs",
    )
    exp.add_argument("--camera-id", required=True, help="Camera ID to export")
    exp.add_argument("--archive", default="data/archive", help="Local archive directory")
    exp.add_argument("--output-dir", default=None, help="Destination folder path")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "collect":
        cameras = load_cameras(args.cameras)
        store = ArchiveStore(
            archive_dir=args.archive,
            s3_bucket=args.s3_bucket,
            s3_prefix=args.s3_prefix,
            worker_id=args.worker_id,
        )
        summary = collect_once(cameras, store, rps=args.rps)
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "verify":
        result = verify_archive(args.archive, latest_only=args.latest)
        print(json.dumps(result, indent=2))
        return 0 if result["all_intact"] else 1

    if args.command == "export-frames":
        cam = next((c for c in _load_cameras() if c["id"] == args.camera_id), None)
        if not cam:
            print(f"Camera not found: {args.camera_id}", file=sys.stderr)
            return 1
        entries = [e for e in _load_archive_entries() if e.get("camera_id") == args.camera_id]
        out_dir = (
            Path(args.output_dir)
            if args.output_dir
            else Path("exports") / sanitize_location(str(cam.get("title") or args.camera_id))
        )
        result = export_camera_frames_to_dir(
            cam=cam,
            entries=entries,
            archive_dir=Path(args.archive),
            output_dir=out_dir,
        )
        print(json.dumps(result, indent=2))
        return 0

    print(f"Unknown command: {args.command}", file=sys.stderr)
    return 2
