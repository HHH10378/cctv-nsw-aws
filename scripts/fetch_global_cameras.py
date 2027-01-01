"""Fetch live traffic & webcam feeds from global jurisdictions."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "cameras_global.json"
HEADERS = {"User-Agent": "Mozilla/5.0"}


def _get_json(url: str, headers: dict[str, str] | None = None, timeout: float = 15.0):
    req = urllib.request.Request(url, headers={**HEADERS, **(headers or {})})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))


def main() -> None:
    cams: list[dict] = []

    # 1. TfL London JamCams (sample 25)
    try:
        tfl = _get_json("https://api.tfl.gov.uk/Place/Type/JamCam")
        added = 0
        for p in tfl:
            props = {x["key"]: x["value"] for x in p.get("additionalProperties", [])}
            img = props.get("imageUrl")
            if not img or p.get("lat") is None or p.get("lon") is None:
                continue
            cid = p.get("id", added)
            cams.append(
                {
                    "id": f"uk_tfl_{cid}",
                    "title": p.get("commonName", "London JamCam"),
                    "view": props.get("view", "TfL JamCam"),
                    "direction": "",
                    "region": "London (UK)",
                    "url": img,
                    "lat": float(p["lat"]),
                    "lon": float(p["lon"]),
                }
            )
            added += 1
            if added >= 25:
                break
        print(f"TfL London: {added} cameras")
    except Exception as exc:
        print(f"TfL London error: {exc}")

    # 2. Singapore data.gov.sg Traffic Images
    try:
        sg = _get_json("https://api.data.gov.sg/v1/transport/traffic-images")
        sg_cams = (sg.get("items") or [{}])[0].get("cameras") or []
        added = 0
        for c in sg_cams[:25]:
            loc = c.get("location") or {}
            if not c.get("image") or loc.get("latitude") is None:
                continue
            cid = c.get("camera_id", added)
            cams.append(
                {
                    "id": f"sg_lta_{cid}",
                    "title": f"Singapore Cam {cid}",
                    "view": "LTA Expressways & Roads",
                    "direction": "",
                    "region": "Singapore (SG)",
                    "url": c["image"],
                    "lat": float(loc["latitude"]),
                    "lon": float(loc["longitude"]),
                }
            )
            added += 1
        print(f"Singapore: {added} cameras")
    except Exception as exc:
        print(f"Singapore error: {exc}")

    # 3. QLDTraffic (Australia)
    qld_key = (os.getenv("QLD_TRAFFIC_API_KEY") or "").strip()
    if qld_key:
        try:
            qld = _get_json(f"https://api.qldtraffic.qld.gov.au/v1/webcams?apikey={qld_key}")
            feats = qld.get("features") or []
            added = 0
            for f in feats:
                p = f.get("properties") or {}
                geom = f.get("geometry") or {}
                coords = geom.get("coordinates") or []
                img = p.get("image_url")
                if not img or len(coords) < 2:
                    continue
                cams.append(
                    {
                        "id": f"au_qld_{p.get('id', added)}",
                        "title": p.get("description") or p.get("locality") or "QLD Camera",
                        "view": f"{p.get('locality', '')} ({p.get('district', 'QLD')})".strip(),
                        "direction": p.get("direction") or "",
                        "region": "QLD (AU)",
                        "url": img,
                        "lat": float(coords[1]),
                        "lon": float(coords[0]),
                    }
                )
                added += 1
                if added >= 25:
                    break
            print(f"QLD (AU): {added} cameras")
        except Exception as exc:
            print(f"QLD error: {exc}")
    else:
        print("QLD skipped: QLD_TRAFFIC_API_KEY not set")

    # 4. Windy Webcams API v3 (AU / Queensland)
    windy_key = (os.getenv("WINDY_API_KEY") or "").strip()
    if windy_key:
        regions = [
            ("AU", "AU / QLD (Windy)"),
        ]
        for cc, label in regions:
            try:
                url = (
                    f"https://api.windy.com/webcams/api/v3/webcams"
                    f"?countries={cc}&limit=10&include=images,location"
                )
                data = _get_json(url, headers={"x-windy-api-key": windy_key})
                added = 0
                for wc in data.get("webcams") or []:
                    loc = wc.get("location") or {}
                    imgs = wc.get("images") or {}
                    cur = imgs.get("current") or {}
                    img = cur.get("preview") or cur.get("thumbnail")
                    if not img or loc.get("latitude") is None or loc.get("longitude") is None:
                        continue
                    cams.append(
                        {
                            "id": f"windy_{cc.lower()}_{wc.get('webcamId', added)}",
                            "title": wc.get("title") or f"{label} Cam",
                            "view": f"{loc.get('city', '')}, {loc.get('region', '')}".strip(", "),
                            "direction": "",
                            "region": label,
                            "url": img,
                            "lat": float(loc["latitude"]),
                            "lon": float(loc["longitude"]),
                        }
                    )
                    added += 1
                print(f"{label}: {added} cameras")
            except Exception as exc:
                print(f"{label} error: {exc}")
    else:
        print("Windy skipped: WINDY_API_KEY not set")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(cams, indent=2), encoding="utf-8")
    print(f"Saved {len(cams)} global cameras -> {OUT}")


if __name__ == "__main__":
    main()
