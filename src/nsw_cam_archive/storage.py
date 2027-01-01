"""Local byte-range bundle storage and optional S3 upload."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ArchiveStore:
    """Stores valid JPEGs in append-only binary bundles with a JSONL index."""

    def __init__(
        self,
        archive_dir: str | Path,
        s3_bucket: str | None = None,
        s3_prefix: str = "archive",
        worker_id: str | None = None,
    ) -> None:
        self.root = Path(archive_dir)
        self.bundles_dir = self.root / "bundles"
        self.index_dir = self.root / "index"
        self.bundles_dir.mkdir(parents=True, exist_ok=True)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.s3_bucket = s3_bucket or os.getenv("ARCHIVE_S3_BUCKET") or None
        self.s3_prefix = (s3_prefix or os.getenv("ARCHIVE_S3_PREFIX") or "archive").strip("/")
        self.worker_id = worker_id or os.getenv("WORKER_ID") or "local"

    def _run_stem(self, ts: datetime) -> str:
        return ts.strftime("%Y%m%dT%H%M%SZ") + f"_{self.worker_id}"

    def write_pass(self, observations: list[dict[str, Any]], payloads: dict[str, bytes]) -> dict[str, Any]:
        """Persist a single collection pass's bundle and JSONL index."""
        now = datetime.now(timezone.utc)
        stem = self._run_stem(now)
        bundle_rel: str | None = None
        bundle_path: Path | None = None
        bytes_bundled = 0

        if payloads:
            bundle_rel = f"bundles/{stem}.bin"
            bundle_path = self.root / bundle_rel
            with bundle_path.open("wb") as bf:
                for obs in observations:
                    cam_id = obs["camera_id"]
                    if obs["quality"] == "valid" and cam_id in payloads:
                        raw = payloads[cam_id]
                        offset = bf.tell()
                        bf.write(raw)
                        obs["bundle_file"] = bundle_rel
                        obs["byte_offset"] = offset
                        obs["byte_length"] = len(raw)
                        bytes_bundled += len(raw)

        index_rel = f"index/{stem}.jsonl"
        index_path = self.root / index_rel
        with index_path.open("w", encoding="utf-8") as idxf:
            for obs in observations:
                idxf.write(json.dumps(obs, sort_keys=True) + "\n")

        if self.s3_bucket:
            self._upload_to_s3(index_path, index_rel)
            if bundle_path and bundle_rel:
                self._upload_to_s3(bundle_path, bundle_rel)

        return {
            "index_file": index_rel,
            "bundle_file": bundle_rel,
            "bytes_bundled": bytes_bundled,
        }

    def _upload_to_s3(self, local_path: Path, rel_key: str) -> None:
        import boto3

        key = f"{self.s3_prefix}/{rel_key}" if self.s3_prefix else rel_key
        boto3.client("s3").upload_file(str(local_path), self.s3_bucket, key)


def verify_archive(archive_dir: str | Path, latest_only: bool = False) -> dict[str, Any]:
    """Verify byte-range SHA-256 integrity of valid observations in the archive."""
    root = Path(archive_dir)
    index_dir = root / "index"
    if not index_dir.exists():
        return {"all_intact": True, "checked": 0, "failures": []}

    checked = 0
    failures: list[dict[str, Any]] = []

    index_files = sorted(index_dir.glob("*.jsonl"))
    if latest_only and index_files:
        index_files = [index_files[-1]]

    for index_file in index_files:
        with index_file.open("r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                obs = json.loads(line)
                if obs.get("quality") != "valid":
                    continue
                checked += 1
                bundle_rel = obs.get("bundle_file")
                offset = obs.get("byte_offset")
                length = obs.get("byte_length")
                expected_sha = obs.get("sha256")
                bundle_path = root / bundle_rel if bundle_rel else None
                if not bundle_path or not bundle_path.exists():
                    failures.append(
                        {"index": index_file.name, "line": lineno, "error": "missing bundle"}
                    )
                    continue
                with bundle_path.open("rb") as bf:
                    bf.seek(offset)
                    chunk = bf.read(length)
                actual_sha = hashlib.sha256(chunk).hexdigest()
                if len(chunk) != length or actual_sha != expected_sha:
                    failures.append(
                        {
                            "index": index_file.name,
                            "line": lineno,
                            "camera_id": obs.get("camera_id"),
                            "error": "sha256 mismatch",
                        }
                    )

    return {
        "all_intact": len(failures) == 0,
        "checked": checked,
        "failures": failures,
    }
