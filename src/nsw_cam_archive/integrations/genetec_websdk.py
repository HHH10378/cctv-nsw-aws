"""Zero-dependency Genetec Security Center Web SDK REST client."""

from __future__ import annotations

import base64
import json
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from nsw_cam_archive.config import ModuleConfig


class GenetecWebSdkClient:
    """Client for Genetec Security Center Web SDK (Basic -> Bearer auth, fail-open)."""

    def __init__(self, config: ModuleConfig) -> None:
        self.config = config
        self._token: str = ""
        self._token_expiry: float = 0.0
        self._seen_keys: set[str] = set()
        self._mapping: dict[str, Any] = self._load_mapping()

    def _load_mapping(self) -> dict[str, Any]:
        path = Path(self.config.genetec_mapping_file)
        if path.exists() and path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _ssl_context(self) -> ssl.SSLContext:
        if self.config.genetec_verify_tls:
            return ssl.create_default_context()
        return ssl._create_unverified_context()

    @property
    def is_configured(self) -> bool:
        return bool(
            self.config.genetec_enabled
            and self.config.genetec_base_url
            and self.config.genetec_username
        )

    def authenticate(self, timeout: float = 5.0) -> str:
        """Exchange Basic credentials for a temporary Bearer token via /api/webtoken."""
        if not self.config.genetec_base_url:
            raise RuntimeError("GENETEC_BASE_URL is not configured")
        creds = f"{self.config.genetec_username}:{self.config.genetec_password}".encode("utf-8")
        basic = base64.b64encode(creds).decode("ascii")
        req = urllib.request.Request(
            f"{self.config.genetec_base_url}/api/webtoken",
            data=b"{}",
            method="POST",
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Genetec-Application-Id": self.config.genetec_app_id,
            },
        )
        with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_context()) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        token = data.get("token") or data.get("Token") or data.get("access_token") or ""
        if not token:
            raise RuntimeError("Genetec /api/webtoken response missing token")
        expires_in = float(data.get("expires_in") or data.get("ExpiresIn") or 300)
        self._token = token
        self._token_expiry = time.monotonic() + max(30.0, expires_in - 15.0)
        return token

    def _ensure_token(self, timeout: float = 5.0) -> str:
        if self._token and time.monotonic() < self._token_expiry:
            return self._token
        return self.authenticate(timeout=timeout)

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        retry_auth: bool = True,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        if not self.is_configured:
            return {"ok": False, "mode": "disabled", "error": "Genetec Web SDK not configured"}

        try:
            token = self._ensure_token(timeout=timeout)
        except Exception as exc:
            return {"ok": False, "status": 0, "error": str(exc)}

        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{self.config.genetec_base_url}{path}",
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Genetec-Application-Id": self.config.genetec_app_id,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_context()) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw.strip() else {}
                return {"ok": True, "status": resp.status, "response": parsed}
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and retry_auth:
                self._token = ""
                self._token_expiry = 0.0
                return self._request(method, path, payload=payload, retry_auth=False, timeout=timeout)
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            return {"ok": False, "status": exc.code, "error": err_body or exc.reason}
        except Exception as exc:
            return {"ok": False, "status": 0, "error": str(exc)}

    def health_check(self) -> dict[str, Any]:
        if not self.is_configured:
            return {"ok": False, "error": "not configured"}
        try:
            self._ensure_token(timeout=3.0)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def status(self) -> dict[str, Any]:
        mapped = len(self._mapping.get("cameras") or {})
        if not self.is_configured:
            return {
                "enabled": self.config.genetec_enabled,
                "configured": False,
                "base_url": self.config.genetec_base_url,
                "mapped_cameras": mapped,
                "connected": False,
                "mode": "disabled",
            }
        hc = self.health_check()
        connected = bool(hc.get("ok"))
        return {
            "enabled": True,
            "configured": True,
            "base_url": self.config.genetec_base_url,
            "mapped_cameras": mapped,
            "connected": connected,
            "mode": "connected" if connected else "offline",
            "error": hc.get("error"),
        }

    def resolve_camera_guid(self, camera_id: str) -> str | None:
        cams = self._mapping.get("cameras") or {}
        entry = cams.get(camera_id)
        if isinstance(entry, dict):
            return entry.get("genetec_camera_guid")
        return None

    def raise_custom_event(
        self,
        event_id: int,
        source_guid: str,
        message: str,
        payload: dict[str, Any] | None = None,
        dedup_key: str | None = None,
    ) -> dict[str, Any]:
        if dedup_key and dedup_key in self._seen_keys:
            return {"ok": True, "deduplicated": True}
        res = self._request(
            "POST",
            "/api/events/custom",
            {
                "EventId": event_id,
                "SourceGuid": source_guid,
                "Message": message,
                "Payload": payload or {},
            },
        )
        if res.get("ok") and dedup_key:
            self._seen_keys.add(dedup_key)
        return res

    def trigger_alarm(
        self,
        alarm_id: int,
        source_guid: str,
        context: dict[str, Any] | None = None,
        dedup_key: str | None = None,
    ) -> dict[str, Any]:
        if dedup_key and dedup_key in self._seen_keys:
            return {"ok": True, "deduplicated": True}
        res = self._request(
            "POST",
            "/api/alarms/trigger",
            {
                "AlarmId": alarm_id,
                "SourceGuid": source_guid,
                "Context": context or {},
            },
        )
        if res.get("ok") and dedup_key:
            self._seen_keys.add(dedup_key)
        return res

    def create_bookmark(
        self,
        camera_guid: str,
        timestamp_utc: str,
        text: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/bookmarks",
            {
                "CameraId": camera_guid,
                "Timestamp": timestamp_utc,
                "Message": text,
                "Data": metadata or {},
            },
        )
