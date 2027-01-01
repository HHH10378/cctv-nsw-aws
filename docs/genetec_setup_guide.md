# Genetec Security Center — Plug-and-Play Add-On Commissioning Guide

## Strategic Fit (NSW & Genetec Ecosystem)

- **Existing Footprint:** Sydney Trains (under Transport for NSW) already operates **Genetec Security Center** at scale (**13,000+ cameras across ~300 stations**, plus Genetec Mobile and Sipelia). Presenting this module as a Genetec-native companion aligns directly with NSW's established VMS standard.
- **Zero-License Day 1 Value:** All 253+ public TfNSW road cameras, 23 Maritime HLS streams, and live hazards/carparks run inside our standalone appliance—consuming **0 Genetec Archiver camera licenses** while embedding cleanly inside Security Desk.
- **On-Prem + Cloud Hybrid:** Designed to run on a dedicated on-prem server (e.g., **Dell PowerEdge with NVIDIA GPU** for local VLM/VSS inference) with optional **AWS Sydney (`ap-southeast-2`)** S3 archival sync (`ARCHIVE_S3_BUCKET`).

---

## 1. Deploy the Standalone Appliance

1. Copy `config/genetec_mapping.example.json` to `config/genetec_mapping.json` and update GUIDs as needed.
2. Start the module on your Dell / Linux / Windows host:

```bash
docker compose -f docker-compose.genetec.yml up -d --build
```

- Enable on-prem GPU VSS worker: `docker compose -f docker-compose.genetec.yml --profile gpu up -d`
- Enable optional selective RTSP bridge (`:8554`): `docker compose -f docker-compose.genetec.yml --profile rtsp up -d`
- Verify health: `curl http://localhost:8090/healthz`

---

## 2. Tier 1 — Embed Inside Genetec Security Desk (No Plugin Required)

1. Open **Config Tool** -> **Area view**.
2. Click **Add an entity (`+`)** -> **Tile plugin** -> select **Website**.
3. Set **Web page** URL to:
   - Full map + explorer: `https://<module-host>:8090/?embed=genetec`
   - Single corridor tile (e.g., Old Windsor Rd): `https://<module-host>:8090/?embed=genetec&cam_id=9a00825c-f068-4239-adfb-f258bde9202a`
   - Regional tile: `https://<module-host>:8090/?embed=genetec&region=SYD_WEST`
4. Open **Security Desk** -> **Monitoring** -> drag the Website entity into any canvas tile.

---

## 3. Tier 2 — Connect Genetec Web SDK (Events, Alarms & Bookmarks)

1. In **Config Tool**, verify the **Web SDK** role is active and note its HTTPS base URL (e.g., `https://sc-dir.corp.local:4590`).
2. Create a dedicated service user with the **"Log on using the SDK"** privilege and entity permissions on target cameras/alarms.
3. Set environment variables for `corridor-intel`:
   - `GENETEC_ENABLED=true`
   - `GENETEC_BASE_URL=https://sc-dir.corp.local:4590`
   - `GENETEC_USERNAME=<sdk-user>`
   - `GENETEC_PASSWORD=<sdk-password>`
   - `GENETEC_APP_ID=<DAP production application ID>` *(use `GSC-SDK-EXTENDED` in DAP dev)*
4. Restart the container and verify `/api/genetec/status` returns `"mode": "connected"`.
5. Click **`+ Genetec Bookmark`** inside any camera modal or run `POST /api/genetec/test-event` to verify Event-to-Actions and timeline bookmarks.

---

## 4. Genetec Clearance Evidence Handoff

Every camera modal includes **`↓ Clearance Pack (ZIP+MP4)`** (`/api/export?cam_id=<id>&limit=20&format=clearance`), producing a single ZIP containing:
- `clip.mp4` — H.264 stitched video clip
- `frames/frame_XXX.jpg` — unmodified source JPEGs
- `evidence_manifest.json` — UTC timestamps, GPS, nearby TfNSW hazards, VSS summary, CC BY 4.0 attribution, and per-frame **SHA-256** hashes
- `report.html` — printable audit summary

---

## 5. Path to First-Party Genetec Ownership

- **DAP Registration:** Register `GENETEC_APP_ID` through the Genetec Development Acceleration Program (`DAP@genetec.com`) to receive a production integration part number and signed certificate.
- **Zero-Lock-In Architecture:** Because `GenetecWebSdkClient` (`src/nsw_cam_archive/integrations/genetec_websdk.py`) is cleanly isolated behind `ModuleConfig`, Genetec engineering can later wrap or replace it with a native Security Center server role without touching the collector, VSS pipeline, or UI.
