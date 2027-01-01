"""SQLite-backed incremental archive index for low-RAM, instant frame queries."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any


class ArchiveIndexDB:
    """Thread-safe SQLite index over `archive/index/*.jsonl`."""

    def __init__(self, archive_dir: Path) -> None:
        self.archive_dir = Path(archive_dir)
        self.db_path = self.archive_dir / "index.db"
        self._lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        if self._initialized:
            return
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS parsed_files (
                filename TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS frames (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                camera_id TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                date_str TEXT NOT NULL,
                bundle_file TEXT NOT NULL,
                byte_offset INTEGER NOT NULL,
                byte_length INTEGER NOT NULL,
                size_bytes INTEGER NOT NULL,
                sha256 TEXT,
                cf_pop TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_frames_cam_ts
                ON frames(camera_id, captured_at);
            CREATE INDEX IF NOT EXISTS idx_frames_date
                ON frames(date_str);
            """
        )
        conn.commit()
        self._initialized = True

    def sync(self) -> int:
        """Ingest any new `index/*.jsonl` files into SQLite. Returns count of newly added rows."""
        index_dir = self.archive_dir / "index"
        if not index_dir.exists():
            return 0
        added = 0
        with self._lock:
            conn = self._connect()
            try:
                self._ensure_schema(conn)
                existing = {
                    r[0] for r in conn.execute("SELECT filename FROM parsed_files").fetchall()
                }
                new_files = [
                    p for p in sorted(index_dir.glob("*.jsonl")) if p.name not in existing
                ]
                if not new_files:
                    return 0

                rows_batch: list[tuple[Any, ...]] = []
                files_batch: list[tuple[str]] = []

                for path in new_files:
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
                                bundle = obs.get("bundle_file")
                                if not cid or not bundle:
                                    continue
                                ts = str(obs.get("captured_at") or "")
                                rows_batch.append(
                                    (
                                        cid,
                                        ts,
                                        ts[:10],
                                        bundle,
                                        int(obs.get("byte_offset") or 0),
                                        int(obs.get("byte_length") or 0),
                                        int(obs.get("size_bytes") or 0),
                                        obs.get("sha256"),
                                        obs.get("cf_pop"),
                                    )
                                )
                        files_batch.append((path.name,))
                    except Exception:
                        continue

                    if len(files_batch) >= 100:
                        self._flush_batch(conn, rows_batch, files_batch)
                        added += len(rows_batch)
                        rows_batch.clear()
                        files_batch.clear()

                if files_batch:
                    self._flush_batch(conn, rows_batch, files_batch)
                    added += len(rows_batch)
            finally:
                conn.close()
        return added

    @staticmethod
    def _flush_batch(
        conn: sqlite3.Connection,
        rows_batch: list[tuple[Any, ...]],
        files_batch: list[tuple[str]],
    ) -> None:
        with conn:
            if rows_batch:
                conn.executemany(
                    """
                    INSERT INTO frames (
                        camera_id, captured_at, date_str, bundle_file,
                        byte_offset, byte_length, size_bytes, sha256, cf_pop
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows_batch,
                )
            conn.executemany(
                "INSERT OR IGNORE INTO parsed_files (filename) VALUES (?)",
                files_batch,
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "camera_id": row["camera_id"],
            "captured_at": row["captured_at"],
            "bundle_file": row["bundle_file"],
            "byte_offset": row["byte_offset"],
            "byte_length": row["byte_length"],
            "size_bytes": row["size_bytes"],
            "sha256": row["sha256"],
            "cf_pop": row["cf_pop"],
        }

    def get_summary(self) -> dict[str, Any]:
        self.sync()
        with self._lock:
            conn = self._connect()
            try:
                self._ensure_schema(conn)
                total = conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0]
                dates = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT date_str FROM frames WHERE date_str != '' ORDER BY date_str DESC"
                    ).fetchall()
                ]
                counts = {
                    r[0]: r[1]
                    for r in conn.execute(
                        "SELECT camera_id, COUNT(*) FROM frames GROUP BY camera_id"
                    ).fetchall()
                }
                latest_rows = conn.execute(
                    """
                    SELECT f.* FROM frames f
                    INNER JOIN (
                        SELECT camera_id, MAX(id) AS max_id
                        FROM frames
                        GROUP BY camera_id
                    ) m ON f.id = m.max_id
                    """
                ).fetchall()
                cam_summary: dict[str, Any] = {}
                for row in latest_rows:
                    cid = row["camera_id"]
                    cam_summary[cid] = {
                        "count": counts.get(cid, 0),
                        "latest": self._row_to_dict(row),
                    }
                return {
                    "total_frames": total,
                    "dates": dates,
                    "cameras": cam_summary,
                }
            finally:
                conn.close()

    def get_camera_frames(self, cam_id: str, limit: int = 120, offset: int = 0) -> dict[str, Any]:
        self.sync()
        with self._lock:
            conn = self._connect()
            try:
                self._ensure_schema(conn)
                total = conn.execute(
                    "SELECT COUNT(*) FROM frames WHERE camera_id = ?", (cam_id,)
                ).fetchone()[0]
                rows = conn.execute(
                    """
                    SELECT * FROM frames
                    WHERE camera_id = ?
                    ORDER BY captured_at DESC, id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (cam_id, limit, offset),
                ).fetchall()
                # Return chronological order (oldest -> newest)
                window = [self._row_to_dict(r) for r in reversed(rows)]
                has_older = (offset + len(window)) < total
                return {
                    "camera_id": cam_id,
                    "total": total,
                    "offset": offset,
                    "limit": limit,
                    "has_older": has_older,
                    "frames": window,
                }
            finally:
                conn.close()

    def get_all_camera_frames(self, cam_id: str) -> list[dict[str, Any]]:
        self.sync()
        with self._lock:
            conn = self._connect()
            try:
                self._ensure_schema(conn)
                rows = conn.execute(
                    "SELECT * FROM frames WHERE camera_id = ? ORDER BY captured_at ASC, id ASC",
                    (cam_id,),
                ).fetchall()
                return [self._row_to_dict(r) for r in rows]
            finally:
                conn.close()

    def get_all_entries(self, limit: int = 10000) -> list[dict[str, Any]]:
        self.sync()
        with self._lock:
            conn = self._connect()
            try:
                self._ensure_schema(conn)
                rows = conn.execute(
                    "SELECT * FROM frames ORDER BY captured_at DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                return [self._row_to_dict(r) for r in rows]
            finally:
                conn.close()
