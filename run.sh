#!/usr/bin/env bash
# One-command pipeline: raw files -> warehouse -> discrepancy evidence -> report.
# Assumes the 5 CMS files are in data/raw/old/ and the new-system CSVs in
# data/raw/new/ (see README for the one manual download step). Idempotent.
set -euo pipefail
cd "$(dirname "$0")"

echo "==> [0/5] download (skips files already present)"
python3 -m src.download || echo "    (download step reported issues — see README for the manual new-system step)"

echo "==> [1/5] profile both sources -> output/profile_notes.md"
python3 -m src.profile

echo "==> [2/5] ETL -> data/warehouse.duckdb"
python3 -m src.etl

echo "==> [3/5] compare -> output/discrepancies/*.csv"
python3 -m src.compare

echo "==> [4/5] metrics -> output/metrics.json"
python3 -m src.metrics

echo "==> [5/5] report -> output/report.html"
python3 -m src.report

echo "==> tests"
python3 -m unittest discover -s tests -v

echo ""
echo "Done. Open output/report.html"
