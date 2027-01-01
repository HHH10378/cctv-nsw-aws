"""Fetch live TfNSW Park&Ride commuter car park occupancy."""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_FILE = ROOT / "data" / "carparks_live.json"


def main() -> None:
    key = (os.getenv("TFNSW_API_KEY") or "").strip()
    if not key:
        raise SystemExit("TFNSW_API_KEY is not set.")

    hdrs = {"Authorization": f"apikey {key}", "Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    index = json.loads(
        urllib.request.urlopen(urllib.request.Request("https://api.transport.nsw.gov.au/v1/carpark", headers=hdrs), timeout=15).read()
    )
    facilities: list[dict] = []
    for fid in sorted(index.keys()):
        try:
            d = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(f"https://api.transport.nsw.gov.au/v1/carpark?facility={fid}", headers=hdrs),
                    timeout=10,
                ).read()
            )
            loc = d.get("location") or {}
            lat = loc.get("latitude")
            lon = loc.get("longitude")
            if lat is None or lon is None:
                continue
            spots = int(d.get("spots") or 0)
            occ = int((d.get("occupancy") or {}).get("total") or 0)
            facilities.append(
                {
                    "id": str(fid),
                    "name": d.get("facility_name") or f"Car Park {fid}",
                    "suburb": loc.get("suburb") or "",
                    "spots": spots,
                    "occupied": occ,
                    "available": max(0, spots - occ) if spots else None,
                    "pct_full": round((occ / spots) * 100) if spots else None,
                    "lat": float(lat),
                    "lon": float(lon),
                }
            )
        except Exception:
            continue

    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(facilities),
        "carparks": facilities,
    }
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved {len(facilities)} carparks -> {OUT_FILE}")


if __name__ == "__main__":
    main()
