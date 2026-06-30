# CLAUDE.md — USDS Data Engineer Take-Home: Claims System Comparison Tool

## Mission

Build a reliable data comparison and validation tool that compares outputs of an OLD healthcare claims processing system (CMS DE-SynPUF public data) against a NEW system's outputs (provided zip). **The new system's data intentionally contains injected issues and inconsistencies.** The job is to:

1. Surface every discrepancy class you can find
2. Quantify the impact of each (counts, dollar amounts, % of records affected)
3. Identify trends/patterns (e.g., errors concentrated in a date range, state, claim type, or magnitude pattern)
4. Communicate what the discrepancies mean for accuracy in a clear report

Target effort is a 4–6 hour quality bar, but depth of analysis, analysis strategy, and documentation are the primary evaluation criteria — favor analytical rigor over flashy UI.

## Data Sources

### Old system (source of truth) — CMS DE1.0 Sample 1
Download from:
https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files/cms-2008-2010-data-entrepreneurs-synthetic-public-use-file-de-synpuf/de10-sample-1

Required files:
- DE1.0 Sample 1 2008 Beneficiary Summary File (ZIP)
- DE1.0 Sample 1 2009 Beneficiary Summary File (ZIP)
- DE1.0 Sample 1 2010 Beneficiary Summary File (ZIP)
- DE1.0 Sample 1 2008-2010 Carrier Claims 1 (ZIP)
- DE1.0 Sample 1 2008-2010 Carrier Claims 2 (ZIP)

Reference docs (download and consult for column definitions):
- DE 1.0 Data Users Document (PDF)
- DE 1.0 Codebook (PDF)
- DE 1.0 FAQ (PDF)

### New system outputs
- Zip download: https://47doge.my.salesforce.com/sfc/p/SJ000001tVSP/a/SJ000007lsNV/OYt5MqwLpMbEiubaNa2ynbyYMJEihNLIhWVjXhIog2Y
- Password: SlJxqMl9
- **First step after extraction: profile these files.** Do not assume schema, encoding, delimiters, headers, or row counts match the CMS originals. The injected issues may live in the structure itself, not just the values.

## Tech Stack (keep it simple and defensible)

- **Language:** Python 3.11+
- **Database:** DuckDB (single-file, fast columnar analytics, zero setup — ideal for a reviewer to run locally). SQLite is the fallback if DuckDB is unavailable.
- **Libraries:** pandas/pyarrow for ingest, duckdb for storage + comparison SQL, matplotlib (or plotly) for charts.
- **Report:** A generated HTML report (self-contained, embedded charts) plus a summary in the README. Also export key discrepancy tables to CSV so a reviewer can inspect raw evidence.
- No heavyweight frameworks. No cloud dependencies. Everything must run locally with `pip install -r requirements.txt` and one or two commands.

## Project Structure

```
.
├── README.md              # what it is, how to run it, findings summary
├── FEEDBACK.md            # assignment feedback + time spent (required for submission)
├── requirements.txt
├── data/
│   ├── raw/old/           # CMS downloads (gitignored)
│   ├── raw/new/           # extracted new-system files (gitignored)
│   └── warehouse.duckdb   # built by the pipeline (gitignored)
├── src/
│   ├── download.py        # optional: fetch + unzip CMS files
│   ├── profile.py         # data profiling of both sources (run FIRST)
│   ├── etl.py             # ingest + clean + load to DuckDB
│   ├── compare.py         # discrepancy detection queries/logic
│   ├── metrics.py         # aggregation + trend analysis
│   └── report.py          # generates HTML report + CSV evidence exports
├── sql/                   # comparison queries kept as readable .sql files
├── output/
│   ├── report.html
│   ├── screenshots/
│   └── discrepancies/*.csv
└── tests/                 # sanity tests on comparison logic
```

## Workflow — do these phases in order

### Phase 0: Profiling (do not skip)
Before writing any ETL, profile BOTH datasets and write findings to `output/profile_notes.md`:
- File-level: row counts, column lists, dtypes, encodings, delimiters
- Key fields: `DESYNPUF_ID` (beneficiary key), `CLM_ID` (claim key) — check uniqueness, nulls, format drift (leading zeros stripped? scientific notation? case changes? whitespace?)
- Value distributions on payment columns, date columns, code columns
- Compare schemas old vs new side by side; note every column added/missing/renamed

### Phase 1: ETL
- Load old and new data into DuckDB as `old_*` and `new_*` tables with normalized, typed columns.
- Cleaning must be **non-destructive and logged**: keep raw values alongside cleaned values where transformation was needed (e.g., `clm_pmt_amt_raw`, `clm_pmt_amt`). Every cleaning rule applied should be documented because cleaning decisions ARE analysis decisions here.
- Parse dates carefully — DE-SynPUF dates are YYYYMMDD integers. Watch for invalid dates in the new data (e.g., 20090231, swapped month/day, year drift).
- Treat payment fields as DECIMAL, never float, to avoid manufacturing false penny discrepancies. Compare amounts with exact decimal equality after normalization (or a documented tolerance, e.g., $0.005, with justification).

### Phase 2: Discrepancy Detection
Compare at three levels and keep each finding as its own named check with an evidence CSV:

**A. Structural / completeness**
- Records in old missing from new (dropped records)
- Records in new not in old (phantom/fabricated records)
- Duplicate keys in either system
- Schema mismatches

**B. Field-level (record matched on key, values differ)**
For beneficiaries: demographics (DOB, sex, race, state/county codes), coverage months, chronic condition flags, cost/utilization summary fields.
For carrier claims: claim dates, provider fields (NPIs), diagnosis codes (ICD-9), HCPCS line codes, and especially the money columns: `CLM_PMT_AMT` / line payment amounts, NCH amounts, deductible, coinsurance, allowed charge.

**C. Pattern/trend analysis on the discrepancies themselves** — this is where candidates differentiate. For each discrepancy class, slice by:
- Year / claim date range (errors clustered in a time window?)
- Magnitude and direction (systematic overpayment vs underpayment? fixed offset? percentage scaling? rounding/truncation? sign flips?)
- Beneficiary attributes (concentrated in a state, age band, or coverage type?)
- Digit-level patterns (transposed digits, dropped leading zeros, unit shifts like cents↔dollars, scientific-notation corruption)
- Whether a record-level error cascades (e.g., wrong DESYNPUF_ID format breaks joins and shows up as both a "missing" and a "phantom" record — reconcile these before counting)

Common injected-issue archetypes to actively test for: truncated/renamed columns, ID format mutation (case, padding, prefixes), date corruption, payment scaling or rounding errors, swapped fields, null injection, duplicated rows, deleted rows, encoding artifacts (BOM, mojibake), and code-set corruption (invalid ICD-9/HCPCS values).

### Phase 3: Metrics
Produce, at minimum (the assignment names the first two explicitly):
- Total number of beneficiaries whose data does not match (plus breakdown by which field mismatched)
- Total number of claims whose payments don't match (count, total dollar impact, mean/median delta, direction)
- Match rate per table and per field (a field-level "scorecard" heatmap is very effective)
- Discrepancy trends over time and by category
- An overall accuracy assessment: "If we cut over to the new system today, X% of claims would pay incorrectly, totaling $Y in misdirected payments"

### Phase 4: Report
`report.py` generates `output/report.html` containing:
- Executive summary (top 5 findings in plain English with dollar/record impact)
- Methodology (sources, keys, cleaning rules, comparison tolerances)
- Field-level scorecard table/heatmap
- One chart per major trend (e.g., payment delta over time, error count by category)
- Evidence: sample mismatched records per category with links to the full CSVs
- Implications-for-accuracy section: which issues block cutover vs which are cosmetic

Take screenshots of the report into `output/screenshots/` for submission.

## Quality Rules

- **Determinism:** the full pipeline must rerun from raw files to report with one command (`python -m src.etl && python -m src.compare && python -m src.report` or a single `make all` / `run.sh`).
- **Show your reconciliation math:** missing + phantom + matched + mismatched should account for every record; print this accounting in the report.
- **Never silently coerce:** if a value can't be parsed, count it and report it — unparseable values in the new system are likely intentional plants, not noise to drop.
- **SQL in `/sql` should be readable** — the interviewer will ask you to explain design decisions, so keep logic explicit, not clever.
- **Write `tests/`** with a small synthetic fixture (5–10 rows with known planted errors) proving the comparison logic catches each error class.
- Keep a running `output/findings_log.md` as you discover issues — this becomes the backbone of the report and demonstrates analysis strategy.

## Submission Checklist (from the assessment)

- [ ] Source code (push to the private GitHub repo the recruiter sent)
- [ ] Comparison report (HTML) and/or UI link
- [ ] Screenshots of report/output
- [ ] README.md — project description + exact run instructions (include Python version, install steps, where to place the raw data, expected runtime)
- [ ] FEEDBACK.md — feedback on the assignment, how my expertise fits, **actual duration taken**, suggestions for evaluating candidates
- [ ] `.gitignore` excludes raw data and the DuckDB file (CMS files are large; do not commit them)

## Notes for Claude Code

- Ask before adding any dependency beyond pandas/pyarrow/duckdb/matplotlib.
- The CMS files are large (carrier claims are millions of rows) — use chunked/streamed ingest or DuckDB's native CSV reader; do not load everything into pandas at once.
- If the new-system zip's contents differ from expectations (different file names, formats, or grain), stop and report what you found before building assumptions into the ETL.
- Prefer surfacing more discrepancy detail with evidence over polished visuals; the rubric weights analysis depth and documentation.
