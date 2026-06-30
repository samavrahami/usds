"""
download.py — fetch the raw source files for the comparison tool.

Two sources:
  OLD system (source of truth): CMS DE1.0 Sample 1 public ZIPs (beneficiary + carrier claims).
  NEW system (under test):      a single password-protected ZIP hosted on Salesforce.

Usage:
    python -m src.download              # download everything (new zip first, then CMS)
    python -m src.download --new-only   # only the new-system zip (de-risk the password)
    python -m src.download --old-only   # only the CMS old-system files

Downloads stream to disk (no whole-file buffering) and are skipped if a
non-empty file already exists, so reruns are cheap and idempotent.
The new-system zip is password-protected; the password is applied at EXTRACT
time (see extract step / profile.py), not at download time.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
RAW_OLD = ROOT / "data" / "raw" / "old"
RAW_NEW = ROOT / "data" / "raw" / "new"

# New-system output (password: SlJxqMl9 — applied at extraction time).
NEW_SYSTEM_URL = (
    "https://47doge.my.salesforce.com/sfc/p/SJ000001tVSP/a/"
    "SJ000007lsNV/OYt5MqwLpMbEiubaNa2ynbyYMJEihNLIhWVjXhIog2Y"
)
NEW_SYSTEM_ZIP = RAW_NEW / "new_system.zip"

# CMS DE1.0 Sample 1 public files. URLs verified against the live "DE1.0
# Sample 1" download page. Two quirks worth noting:
#   * The 2010 Beneficiary Summary file is published under a "sample_20"-named
#     ZIP on the Sample-1 page (a CMS naming artifact). profile.py verifies its
#     DESYNPUF_IDs overlap the 2008/2009 Sample-1 beneficiaries to confirm it is
#     the correct Sample-1 file despite the misleading name.
#   * Carrier Claims are hosted on downloads.cms.gov (~113 MB each).
_CMS = "https://www.cms.gov/research-statistics-data-and-systems"
_DL = "https://downloads.cms.gov/files"
CMS_FILES: dict[str, str] = {
    "DE1_0_2008_Beneficiary_Summary_File_Sample_1.zip": f"{_CMS}/downloadable-public-use-files/synpufs/downloads/de1_0_2008_beneficiary_summary_file_sample_1.zip",
    "DE1_0_2009_Beneficiary_Summary_File_Sample_1.zip": f"{_CMS}/downloadable-public-use-files/synpufs/downloads/de1_0_2009_beneficiary_summary_file_sample_1.zip",
    "DE1_0_2010_Beneficiary_Summary_File_Sample_1.zip": f"{_CMS}/statistics-trends-and-reports/synpufs/downloads/de1_0_2010_beneficiary_summary_file_sample_20.zip",
    "DE1_0_2008_to_2010_Carrier_Claims_Sample_1A.zip": f"{_DL}/DE1_0_2008_to_2010_Carrier_Claims_Sample_1A.zip",
    "DE1_0_2008_to_2010_Carrier_Claims_Sample_1B.zip": f"{_DL}/DE1_0_2008_to_2010_Carrier_Claims_Sample_1B.zip",
}

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; USDS-claims-compare/1.0)"}


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.1f} {unit}"
        n /= 1024


def download(url: str, dest: Path, *, label: str) -> bool:
    """Stream `url` to `dest`. Skip if a non-empty file already exists."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        print(f"  [skip] {label}: already present ({_human(dest.stat().st_size)})")
        return True
    print(f"  [get ] {label}: {url}")
    try:
        with requests.get(url, headers=HEADERS, stream=True, timeout=120, allow_redirects=True) as r:
            r.raise_for_status()
            ctype = r.headers.get("Content-Type", "")
            tmp = dest.with_suffix(dest.suffix + ".part")
            total = 0
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    fh.write(chunk)
                    total += len(chunk)
            tmp.rename(dest)
        print(f"         -> saved {_human(total)}  (Content-Type: {ctype})")
        if total == 0:
            print(f"         !! WARNING: 0 bytes written for {label}")
            return False
        return True
    except requests.HTTPError as e:
        print(f"         !! HTTP error for {label}: {e}")
        return False
    except requests.RequestException as e:
        print(f"         !! network error for {label}: {e}")
        return False


MANUAL_NEW_INSTRUCTIONS = f"""
  The new-system file is served through Salesforce's Lightning content-delivery
  flow, which brokers the actual bytes via an in-browser JS (Aura) RPC and cannot
  be reliably scripted with a plain HTTP client. Download it manually (≈30 s):

    1. Open: {NEW_SYSTEM_URL}
    2. When prompted, enter the password: SlJxqMl9
    3. Click the download button.
    4. Save the file as: {NEW_SYSTEM_ZIP}

  Then re-run the pipeline. profile.py / etl.py read from data/raw/new/.
"""


def _looks_like_zip(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(2) == b"PK"
    except OSError:
        return False


def download_new() -> bool:
    print("New-system zip:")
    # If the new-system CSVs are already extracted (downloaded manually under any
    # zip name and unzipped into data/raw/new/), there's nothing to do.
    extracted = list(RAW_NEW.glob("*_NEWSYSTEM.csv"))
    if extracted:
        print(f"  [skip] new-system data already extracted ({len(extracted)} *_NEWSYSTEM.csv present)")
        return True
    if NEW_SYSTEM_ZIP.exists() and _looks_like_zip(NEW_SYSTEM_ZIP):
        print(f"  [skip] new_system.zip: already present ({_human(NEW_SYSTEM_ZIP.stat().st_size)})")
        return True
    ok = download(NEW_SYSTEM_URL, NEW_SYSTEM_ZIP, label="new_system.zip")
    # Salesforce returns an HTML landing page, not the zip, to non-browser clients.
    if not ok or not _looks_like_zip(NEW_SYSTEM_ZIP):
        if NEW_SYSTEM_ZIP.exists():
            NEW_SYSTEM_ZIP.unlink()  # don't leave an HTML page masquerading as a zip
        print("  !! Automated download did not return a ZIP (Salesforce Lightning flow).")
        print(MANUAL_NEW_INSTRUCTIONS)
        return False
    return True


def download_old() -> bool:
    print("CMS old-system files:")
    ok = True
    for name, url in CMS_FILES.items():
        ok = download(url, RAW_OLD / name, label=name) and ok
    return ok


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Download raw source files.")
    ap.add_argument("--new-only", action="store_true", help="download only the new-system zip")
    ap.add_argument("--old-only", action="store_true", help="download only the CMS files")
    args = ap.parse_args(argv)

    results = []
    if not args.old_only:
        results.append(download_new())
    if not args.new_only:
        results.append(download_old())

    print("\nDone." if all(results) else "\nDone with some failures (see warnings above).")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
