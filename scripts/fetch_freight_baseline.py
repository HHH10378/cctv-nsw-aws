"""Download and summarize the National Freight Data Hub NSW traffic count snapshot CSV."""

from __future__ import annotations

import io
import json
import urllib.request
import zipfile
from pathlib import Path

URL = "https://aueprod01ckanstg.blob.core.windows.net/public-catalogue/3296c1a6d5d6d070c97a56c2e839bbd00e1e8d3f_data/NSW_oct21_dec21.zip"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "freight_nsw_summary.json"


def main() -> None:
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    print(f"Downloading {URL} ...")
    raw = urllib.request.urlopen(req, timeout=30).read()
    print(f"Downloaded {len(raw) / 1024 / 1024:.2f} MB")
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = zf.namelist()
        print("Files inside ZIP:", names[:10])
        sample_rows: list[str] = []
        first_csv = next((n for n in names if n.lower().endswith(".csv")), None)
        if first_csv:
            with zf.open(first_csv) as cf:
                for _ in range(5):
                    line = cf.readline().decode("utf-8", errors="replace").strip()
                    if line:
                        sample_rows.append(line)
        OUT.write_text(
            json.dumps(
                {
                    "source": URL,
                    "size_bytes": len(raw),
                    "files": names,
                    "sample_header_and_rows": sample_rows,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Saved summary -> {OUT}")


if __name__ == "__main__":
    main()
