"""Capture one JPEG snapshot every N seconds from a Maritime HLS stream (default: Bermagui)."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path


def capture_frame(stream_url: str, out_path: Path) -> bool:
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg not found in PATH")
    cmd = [
        ff,
        "-y",
        "-loglevel",
        "error",
        "-i",
        stream_url,
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="bermagui")
    parser.add_argument(
        "--stream",
        default="https://d1nm4r8e5x1rwd.cloudfront.net/cw/bermaguicamera.stream/playlist.m3u8",
    )
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    out_dir = Path("data/maritime_archive") / args.name
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    manifest = out_dir / "manifest.jsonl"

    print(f"Capturing maritime stream '{args.name}' every {args.interval}s -> {out_dir.resolve()}")
    while True:
        t0 = time.monotonic()
        now = datetime.now(timezone.utc)
        fname = now.strftime("%Y%m%dT%H%M%SZ") + ".jpg"
        fpath = frames_dir / fname
        try:
            ok = capture_frame(args.stream, fpath)
            if ok:
                data = fpath.read_bytes()
                sha = hashlib.sha256(data).hexdigest()
                rec = {
                    "camera": args.name,
                    "frame": fname,
                    "captured_at": now.isoformat(),
                    "size_bytes": len(data),
                    "sha256": sha,
                }
                with manifest.open("a", encoding="utf-8") as mf:
                    mf.write(json.dumps(rec) + "\n")
                print(f"[{now.isoformat()}] Saved {fname} ({len(data)/1024:.1f} KB, sha256={sha[:12]})", flush=True)
            else:
                print(f"[{now.isoformat()}] FAILED to capture frame", flush=True)
        except Exception as exc:
            print(f"[{now.isoformat()}] ERROR: {exc}", flush=True)

        if args.once:
            break
        elapsed = time.monotonic() - t0
        sleep_for = max(1.0, args.interval - elapsed)
        time.sleep(sleep_for)


if __name__ == "__main__":
    main()
