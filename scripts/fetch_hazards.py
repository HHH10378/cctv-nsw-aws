"""Fetch live TfNSW hazards (incidents, roadworks, floods, fires, events) and link nearest cameras."""

from __future__ import annotations

import json
import math
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAMERAS_FILE = ROOT / "data" / "cameras_all.json"
OUT_FILE = ROOT / "data" / "hazards_live.json"

ENDPOINTS = {
    "incident": "https://api.transport.nsw.gov.au/v1/live/hazards/incident/open",
    "roadwork": "https://api.transport.nsw.gov.au/v1/live/hazards/roadwork/open",
    "flood": "https://api.transport.nsw.gov.au/v1/live/hazards/flood/open",
    "fire": "https://api.transport.nsw.gov.au/v1/live/hazards/fire/open",
    "majorevent": "https://api.transport.nsw.gov.au/v1/live/hazards/majorevent/open",
    "alpine": "https://api.transport.nsw.gov.au/v1/live/hazards/alpine/open",
}


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _load_nsw_cameras() -> list[dict]:
    if not CAMERAS_FILE.exists():
        return []
    raw = json.loads(CAMERAS_FILE.read_text(encoding="utf-8"))
    out: list[dict] = []
    for feat in raw.get("features", []):
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        p = feat.get("properties") or {}
        if len(coords) < 2 or not p.get("href"):
            continue
        out.append(
            {
                "id": str(feat.get("id") or p.get("title", "cam")).lower().replace(" ", "_"),
                "title": p.get("title") or "Untitled camera",
                "lon": float(coords[0]),
                "lat": float(coords[1]),
            }
        )
    return out


def _nearest_cameras(lat: float, lon: float, cams: list[dict], limit: int = 3, max_km: float = 15.0) -> list[dict]:
    ranked = []
    for c in cams:
        d = _haversine_km(lat, lon, c["lat"], c["lon"])
        if d <= max_km:
            ranked.append((d, c))
    ranked.sort(key=lambda x: x[0])
    return [{"id": c["id"], "title": c["title"], "distance_km": round(d, 2)} for d, c in ranked[:limit]]


def main() -> None:
    key = (os.getenv("TFNSW_API_KEY") or "").strip()
    if not key:
        raise SystemExit("TFNSW_API_KEY is not set.")

    hdrs = {"Authorization": f"apikey {key}", "Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    cams = _load_nsw_cameras()
    hazards: list[dict] = []
    counts: dict[str, int] = {}

    for kind, url in ENDPOINTS.items():
        try:
            req = urllib.request.Request(url, headers=hdrs)
            data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
            feats = data.get("features") or []
            counts[kind] = len(feats)
            for f in feats:
                coords = (f.get("geometry") or {}).get("coordinates") or []
                if len(coords) < 2:
                    continue
                lon, lat = float(coords[0]), float(coords[1])
                p = f.get("properties") or {}
                roads = p.get("roads") or []
                road_summary = ""
                if roads and isinstance(roads, list) and isinstance(roads[0], dict):
                    road_summary = roads[0].get("mainStreet") or roads[0].get("locationQualifier") or ""
                hazards.append(
                    {
                        "id": f"{kind}_{f.get('id')}",
                        "kind": kind,
                        "headline": p.get("headline") or p.get("displayName") or kind.title(),
                        "category": p.get("mainCategory") or kind.upper(),
                        "advice": p.get("adviceA") or "",
                        "other_advice": p.get("otherAdvice") or "",
                        "expected_delay": p.get("expectedDelay") or "",
                        "is_major": bool(p.get("isMajor")),
                        "road": road_summary,
                        "last_updated": p.get("lastUpdated"),
                        "lat": lat,
                        "lon": lon,
                        "nearest_cameras": _nearest_cameras(lat, lon, cams),
                    }
                )
        except Exception as exc:
            print(f"WARN {kind}: {exc}")
            counts[kind] = 0

    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "hazards": hazards,
    }
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved {len(hazards)} hazards -> {OUT_FILE} | counts={counts}")


if __name__ == "__main__":
    main()
