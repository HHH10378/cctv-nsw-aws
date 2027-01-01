"""Export all archived frames for a camera into a VSS-ready folder (+ MP4 if ffmpeg exists)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

CAM_ID = sys.argv[1] if len(sys.argv) > 1 else "9a00825c-f068-4239-adfb-f258bde9202a"
OUT_DIR = Path(sys.argv[2] if len(sys.argv) > 2 else "vss_demo_old_windsor")
ROOT = Path("data/archive")


def main() -> None:
    frames_dir = OUT_DIR / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    records: list[dict] = []
    for idx_file in sorted((ROOT / "index").glob("*.jsonl")):
        for line in idx_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obs = json.loads(line)
            if obs.get("quality") == "valid" and obs.get("camera_id") == CAM_ID:
                records.append(obs)

    records.sort(key=lambda r: r["captured_at"])
    manifest = OUT_DIR / "manifest.jsonl"
    with manifest.open("w", encoding="utf-8") as mf:
        for i, obs in enumerate(records, start=1):
            bf = ROOT / obs["bundle_file"]
            with bf.open("rb") as f:
                f.seek(obs["byte_offset"])
                data = f.read(obs["byte_length"])
            fname = f"frame_{i:04d}.jpg"
            (frames_dir / fname).write_bytes(data)
            mf.write(
                json.dumps(
                    {
                        "frame": fname,
                        "index": i,
                        "captured_at": obs["captured_at"],
                        "size_bytes": obs["size_bytes"],
                        "sha256": obs["sha256"],
                    }
                )
                + "\n"
            )

    print(f"Extracted {len(records)} frames -> {frames_dir.resolve()}")
    print(f"Manifest -> {manifest.resolve()}")
    if records:
        start_ts = records[0]["captured_at"]
        end_ts = records[-1]["captured_at"]
        print(f"Range: {start_ts} -> {end_ts}")

    ff = shutil.which("ffmpeg")
    if ff and records:
        mp4 = OUT_DIR / "timelapse.mp4"
        cmd = [
            ff,
            "-y",
            "-framerate",
            "8",
            "-i",
            str(frames_dir / "frame_%04d.jpg"),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(mp4),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            print(f"MP4 created: {mp4.resolve()} ({mp4.stat().st_size / 1024 / 1024:.2f} MB)")
        else:
            print("ffmpeg failed:", res.stderr[-200:])
    else:
        print("ffmpeg not found in PATH — frames + manifest are ready for VSS.")


if __name__ == "__main__":
    main()
