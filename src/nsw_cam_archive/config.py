"""Centralised configuration for the standalone NSW Corridor & Genetec add-on module."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ModuleConfig:
    """Runtime settings loaded from environment variables."""

    host: str = "127.0.0.1"
    port: int = 8095
    frame_ancestors: str = "*"
    api_token: str = ""
    auth_enabled: bool = False
    s3_bucket: str = ""
    s3_prefix: str = "archive"
    genetec_enabled: bool = False
    genetec_base_url: str = ""
    genetec_username: str = ""
    genetec_password: str = ""
    genetec_app_id: str = "nsw-corridor-intel"
    genetec_verify_tls: bool = True
    genetec_mapping_file: str = "config/genetec_mapping.json"

    @classmethod
    def from_env(cls) -> ModuleConfig:
        port_raw = os.getenv("EXPLORER_PORT", "8095").strip()
        try:
            port = int(port_raw)
        except ValueError:
            port = 8095
        return cls(
            host=os.getenv("EXPLORER_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=port,
            frame_ancestors=os.getenv("FRAME_ANCESTORS", "*").strip() or "*",
            api_token=os.getenv("EXPLORER_API_TOKEN", "").strip(),
            auth_enabled=_env_bool("EXPLORER_AUTH_ENABLED", True),
            s3_bucket=os.getenv("ARCHIVE_S3_BUCKET", "").strip(),
            s3_prefix=os.getenv("ARCHIVE_S3_PREFIX", "archive").strip() or "archive",
            genetec_enabled=_env_bool("GENETEC_ENABLED", False),
            genetec_base_url=os.getenv("GENETEC_BASE_URL", "").strip().rstrip("/"),
            genetec_username=os.getenv("GENETEC_USERNAME", "").strip(),
            genetec_password=os.getenv("GENETEC_PASSWORD", "").strip(),
            genetec_app_id=os.getenv("GENETEC_APP_ID", "nsw-corridor-intel").strip()
            or "nsw-corridor-intel",
            genetec_verify_tls=_env_bool("GENETEC_VERIFY_TLS", True),
            genetec_mapping_file=os.getenv(
                "GENETEC_MAPPING_FILE", "config/genetec_mapping.json"
            ).strip()
            or "config/genetec_mapping.json",
        )
