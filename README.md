# NSW Traffic Camera Archive & Explorer (`cctv-nsw-aws`)

Lightweight, SHA-256 verified collector, interactive map/timeline Explorer UI, EXIF frame exporter, Genetec Web SDK add-on, and AWS infrastructure for Transport for NSW (TfNSW) Live Traffic & Maritime cameras.

## Features

- **Rate-Limited Collector & Verified Bundled Archive** (`src/nsw_cam_archive/collector.py`, `storage.py`, `validator.py`)
  - Collects all 253 NSW traffic cameras on a configurable cadence (e.g. 60s), validates JPEG structure, packs frames into compact `.bin` bundles (~28 MB/pass) with `index/*.jsonl` byte-range manifests, and verifies SHA-256 integrity.
- **Fast Explorer Web UI** (`src/nsw_cam_archive/web.py`, `web/index.html`)
  - Interactive Leaflet map with NSW, global, and maritime cameras, live hazards, car parks, and freight overlays.
  - Incremental in-memory archive index (`/api/archive/summary`) and paginated 120-frame modal scrubbing (`/api/camera/frames`) for instant tile opening.
- **Username/Password Auth & Hidden Admin Panel** (`src/nsw_cam_archive/auth.py`)
  - PBKDF2-HMAC-SHA256 password hashing in `data/users.json` with `HttpOnly` session cookies.
  - Admins can add, disable, reset passwords, or delete users from the **Admin Users** panel; regular users cannot see any admin UI and `/api/admin/*` enforces `403 Forbidden`.
- **Persistent Background Exports & EXIF Frame Exporter** (`src/nsw_cam_archive/exporter.py`)
  - **Individual EXIF-Tagged JPEGs**: Select any camera tile and destination folder (with native folder picker) to export all archived frames as `<location>_<yyyymmddHHMMSS>.jpg` with lossless EXIF metadata (GPS coordinates, compass bearing, local/UTC timestamps, camera info, SHA-256, CloudFront PoP).
  - **Clearance Pack (ZIP + H.264 MP4)**: Stitches frames + SHA-256 manifest + HTML report.
  - Background job queue persisted to `data/exports/jobs.json` with live progress bars that survive page refreshes.
- **Genetec Security Center Web SDK Add-On** (`src/nsw_cam_archive/integrations/genetec_websdk.py`)
  - Optional bookmarking, custom events, and alarm triggers (see [docs/genetec_setup_guide.md](docs/genetec_setup_guide.md)).

---

## Quick Start (Local)

```powershell
# 1. Install dependencies
pip install -e .
pip install pillow piexif

# 2. Start the Explorer Web UI (http://127.0.0.1:8095)
$env:PYTHONPATH = "src"
$env:EXPLORER_ADMIN_USER = "admin"
$env:EXPLORER_ADMIN_PASSWORD = "ChangeMe!2027"
python -m nsw_cam_archive.web

# 3. Run the 60-second collector loop (all 253 NSW cameras)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run_local_loop.ps1 -Cameras data/all_253.json -IntervalSeconds 60 -Rps 6.0
```

### CLI Commands

```powershell
# Single collection pass
python -m nsw_cam_archive collect --cameras data/all_253.json --archive data/archive --once --rps 6.0

# Verify SHA-256 byte-range integrity of the latest pass
python -m nsw_cam_archive verify --archive data/archive --latest

# Export all archived frames for one camera as EXIF-tagged JPEGs
python -m nsw_cam_archive export-frames --camera-id <camera_id> --output-dir exports/<location>
```

---

## AWS Deployment (`ap-southeast-2` Sydney — $30/mo Starter Budget)

Infrastructure is defined in [infra/terraform/main.tf](infra/terraform/main.tf):
- **S3 Archive Bucket** with versioning and an automated cost-control lifecycle policy:
  - `archive/index/*` stays in **S3 Standard** for instant timeline search.
  - `archive/bundles/*` transitions to **Glacier Instant Retrieval** at Day 2 and **Glacier Deep Archive** at Day 7.
- **AWS Budget** (`nsw-cam-archive-monthly-30usd`) capped at **$30 USD/month**.
- **ECR Repository**, **ECS Fargate Cluster & Task Definition**, **IAM Roles**, and **CloudWatch Logs** (14-day retention).

```powershell
cd infra/terraform
terraform init
terraform apply
```

---

## Running Tests

```powershell
$env:PYTHONPATH = "src"
pytest -q
```

---

## Attribution

Camera feeds and metadata are sourced from **Transport for NSW Open Data (CC BY 4.0)**.
