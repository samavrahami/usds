# Claims System Comparison Tool — USDS Data Engineer Take-Home

A reproducible ETL + comparison pipeline that validates a **NEW** healthcare claims
processing system against the **OLD** system of record (CMS DE-SynPUF Sample 1, 2008–2010).
It surfaces, quantifies, reconciles, and characterizes every discrepancy class injected into
the new system's data, and reports the implications for accuracy and a system cutover.

**Stack:** Python 3.11+ · DuckDB (single-file columnar store) · pandas/pyarrow (ingest) ·
matplotlib (charts). One manual download step; everything else runs locally with two commands.

---

## Headline findings

> If the new system were cut over today, **0.41% of claims (19,643) would pay incorrectly,
> totaling ~$2.40M misdirected.** The new system reproduces most records exactly, but the
> injected defects are real and cutover-blocking.

| Finding | Impact |
|---|---|
| **Phantom (fabricated) carrier claims** | **4,777** claims with no old counterpart (0 real claims dropped), carrying **$2.25M** of payment; 4,737 ride on corrupted beneficiary IDs |
| **Payment tampering on real claims** | **14,866** matched claims mis-pay, net **−$119,556** (gross $158,436). Dominant plants: **10% haircut (0.90×) on 6,041 claims** and **466 claims zeroed to $0** (−$47,410) |
| **Beneficiary ID corruption** | **159** IDs overwritten with a `ZZ`+random pattern — recovered 1:1 by payload fingerprint, so reconciled cleanly |
| **Impossible claim dates** | **465** claims with `CLM_FROM_DT = 20231332` (year 2023, month 13, day 32) |
| **Beneficiary field edits** | **502** beneficiaries with ≥1 altered field (mostly `BENE_BIRTH_DT`, reimbursement, coverage months) |

Match rates: **beneficiary 99.85%**, **claim payment 99.69%**. Full reconciliation ties out
exactly (matched + recovered + missing + phantom = source totals). See `output/report.html`.

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

**1. Get the data.** The 5 public CMS files download automatically:

```bash
python -m src.download        # fetches CMS old-system files into data/raw/old/
```

The new-system zip is served through a Salesforce Lightning (in-browser) flow that cannot be
scripted reliably, so download it once by hand:

- Open: <https://47doge.my.salesforce.com/sfc/p/SJ000001tVSP/a/SJ000007lsNV/OYt5MqwLpMbEiubaNa2ynbyYMJEihNLIhWVjXhIog2Y>
- Password: `SlJxqMl9`
- Save the zip into `data/raw/new/`, then extract it there (yields 5 `*_NEWSYSTEM.csv` files).

**2. Run the entire pipeline with one command:**

```bash
./run.sh                 # download -> profile -> etl -> compare -> metrics -> report -> tests
```

Or run the stages individually (each is independently re-runnable):

```bash
python -m src.profile    # Phase 0: profile both sources       -> output/profile_notes.md
python -m src.etl        # Phase 1: clean + load               -> data/warehouse.duckdb
python -m src.compare    # Phase 2: discrepancy detection      -> output/discrepancies/*.csv
python -m src.metrics    # Phase 3: headline metrics           -> output/metrics.json
python -m src.report     # Phase 4: HTML report                -> output/report.html
python -m unittest discover -s tests   # synthetic-fixture tests for each error class
```

**3. View the results:**

```bash
open output/report.html  # the main deliverable (macOS; use xdg-open on Linux)
```

- **Python:** 3.11+ (developed on 3.12). **Runtime:** ~1–2 min end-to-end after data is present
  (DuckDB scans each 1.2 GB carrier CSV in ~1 s). **Disk:** ~2.5 GB raw CSV + ~1 GB warehouse.
- Raw data and the warehouse are gitignored (CMS files are large).

---

## How it works (design decisions)

- **Profiling first (Phase 0).** `profile.py` discovers structure (encoding, BOM, delimiter,
  header, row counts, per-column null/distinct/min-max, key-field conformance) of *both* systems
  and diffs their schemas — it assumes nothing about the new files. Output: `output/profile_notes.md`.
- **Non-destructive cleaning.** Raw values are kept alongside cleaned ones (`*_raw` for ids/dates).
  Unparseable dates/money are **flagged and counted, never dropped** — in this exercise they are
  likely intentional plants. Money is `DECIMAL`, never float, compared with exact equality.
- **Claim payment is derived.** DE-SynPUF carrier files have no claim-level payment column, so
  claim payment = sum of the 13 `LINE_NCH_PMT_AMT_*` line columns (see `src/schema.py`).
- **ID-mutation reconciliation.** The `ZZ`-corrupted beneficiary IDs are re-identified by an exact
  match on the full 31-column non-ID payload (verified 1:1 — suffix/prefix recovery does *not* work
  because the new ID is random). They are counted as a discrepancy but reconciled so a single
  mutated record is not double-counted as both a dropped and a fabricated beneficiary.
- **Determinism + evidence.** Every stage is independently re-runnable; each named check writes an
  evidence CSV to `output/discrepancies/`. Reconciliation accounting is printed and shown in the report.

## Project layout

```
src/
  download.py   profile.py   etl.py   compare.py   metrics.py   report.py   schema.py
sql/            readable standalone versions of the headline comparison queries
output/
  report.html              self-contained report (embedded charts)
  profile_notes.md         Phase-0 per-column profile of both systems
  findings_log.md          running analysis log (backbone of the report)
  metrics.json             headline metrics
  discrepancies/*.csv      per-check evidence + scorecards + _summary.csv
  screenshots/             report screenshots
tests/          synthetic-fixture tests proving each error class is caught
run.sh          one-command pipeline
```

## Evidence files worth opening

- `output/discrepancies/_summary.csv` — every check, level, count, dollar impact (the scorecard).
- `output/discrepancies/claim_payment_archetypes.csv` — payment-error patterns + $ impact.
- `output/discrepancies/bene_field_scorecard.csv` — per-field beneficiary match rates.
- `output/discrepancies/claim_payment_by_year.csv`, `..._by_state.csv` — trend slices.
- `output/discrepancies/bene_id_mutation_recovered.csv` — the recovered `ZZ` id pairs.
