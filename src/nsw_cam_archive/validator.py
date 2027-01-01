"""Stage 1-2 JPEG response validation."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

JPEG_SOI = b"\xff\xd8"
JPEG_EOI = b"\xff\xd9"


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    quality: str
    reason: str | None
    sha256: str | None
    size_bytes: int
    width: int | None = None
    height: int | None = None


def _probe_dimensions(data: bytes) -> tuple[int | None, int | None]:
    try:
        from io import BytesIO

        from PIL import Image

        with Image.open(BytesIO(data)) as img:
            return img.size
    except Exception:
        return None, None


def validate_jpeg_response(
    status_code: int,
    content_type: str | None,
    body: bytes,
) -> ValidationResult:
    """Validate an HTTP response contains a genuine, complete JPEG image."""
    size = len(body)
    if status_code != 200:
        return ValidationResult(
            ok=False,
            quality="http_error",
            reason=f"unexpected status code: {status_code}",
            sha256=None,
            size_bytes=size,
        )

    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct not in ("image/jpeg", "image/jpg"):
        return ValidationResult(
            ok=False,
            quality="corrupt",
            reason=f"unexpected content-type: {ct or 'missing'}",
            sha256=None,
            size_bytes=size,
        )

    if size < 4 or not body.startswith(JPEG_SOI) or not body.endswith(JPEG_EOI):
        return ValidationResult(
            ok=False,
            quality="corrupt",
            reason="invalid JPEG SOI/EOI markers",
            sha256=None,
            size_bytes=size,
        )

    digest = hashlib.sha256(body).hexdigest()
    width, height = _probe_dimensions(body)
    return ValidationResult(
        ok=True,
        quality="valid",
        reason=None,
        sha256=digest,
        size_bytes=size,
        width=width,
        height=height,
    )
