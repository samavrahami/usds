# Walkthrough & Study Guide — everything I built and *why*

This is your private companion to defend the project in an interview. It explains the
reasoning behind every decision, the tech-stack trade-offs, the analytical choices, and the
questions you're most likely to be asked (with answers). Read it top to bottom once; skim the
Q&A before the interview.

Repo at a glance:

```
src/download.py   fetch raw files            sql/        readable comparison queries
src/profile.py    Phase 0 profiling          tests/      synthetic-fixture tests
src/etl.py        Phase 1 load + clean       output/     report, evidence CSVs, logs, screenshots
src/compare.py    Phase 2 discrepancies      run.sh      one-command pipeline
src/metrics.py    Phase 3 accuracy metrics   README.md   what + how to run
src/report.py     Phase 4 HTML report        FEEDBACK.md assignment feedback
src/schema.py     shared column definitions
```

---

## 1. The mission and the mental model

**The job:** compare an OLD claims system (CMS DE-SynPUF public data — the *source of truth*)
against a NEW system's output that has **intentionally injected errors**. Surface every
discrepancy class, quantify its impact in records and dollars, find trends, and communicate what
it means for accuracy.

**The mental model I worked from:** this is a *data reconciliation* problem, not a "diff two
files" problem. The single most important insight is that **errors can hide each other and
double-count if you're naive.** The textbook trap here: when a beneficiary's ID is corrupted, that
one record shows up as *both* a "missing" record (its old ID vanished) *and* a "phantom" record
(a new ID appeared). If you just count set differences, you report two errors for one underlying
event and never realize they're the same record. So the governing principle became:

> **Profile before you trust. Reconcile before you count. Account for every record.**

Everything downstream — keeping raw values, the payload-fingerprint recovery, the
"missing + phantom + matched + recovered = source total" check — flows from that principle.

---

## 2. Tech stack — every choice and the alternatives I rejected

### Language: Python 3.11+
Standard for data engineering; the CMS reference tooling and every library I need are first-class.
Nothing exotic.

### Store / compute engine: **DuckDB** ← the most important choice
**Why DuckDB:**
- **It's an embedded, single-file, columnar OLAP database.** Zero setup — the reviewer runs
  `pip install duckdb` and it works; no server, no Docker, no cloud. That matters because the
  assignment explicitly wants something a reviewer can run locally.
- **It reads CSV natively and extremely fast.** It scanned each **1.2 GB / 2.37M-row carrier file
  in ~1 second**. It does this with a vectorized, multi-threaded, out-of-core engine, so I never
  had to load 2.5 GB into RAM.
- **SQL is the right language for set reconciliation.** Joins, `FULL OUTER JOIN`, `FILTER`,
  `IS DISTINCT FROM` (null-safe comparison), `SUMMARIZE` — the comparison logic is naturally
  relational, and SQL keeps it explicit and reviewable.
- **`DECIMAL` support** lets me compare money exactly (see §5).

**Alternatives I considered and why I passed:**
- **pandas alone** — would have to stream/chunk the 2.5 GB of carrier CSV manually to avoid blowing
  out memory, and join logic in pandas is more error-prone and slower than SQL joins. I still use
  pandas, but only for light reshaping and to feed matplotlib.
- **SQLite** — row-oriented, no `DECIMAL`/columnar speed; full-table scans over 4.7M×142 would be
  painfully slow. It's the documented fallback in the brief, but DuckDB is strictly better here.
- **Postgres / a real server** — setup burden defeats "reviewer runs it locally in one command."
- **Spark / cloud warehouse** — massive overkill for 2.5 GB; violates "no cloud, keep it simple."
- **Polars** — genuinely good and fast, but I'd still want SQL for the reconciliation, and DuckDB
  gives me both the engine *and* SQL in one dependency.

> **One-liner to remember:** "DuckDB because it's the SQLite of analytics — a zero-setup,
> single-file columnar engine that scans gigabytes per second and speaks the SQL that set-based
> reconciliation naturally wants."

### Ingest: pandas + pyarrow
pyarrow is the fast Arrow-based CSV/columnar bridge between DuckDB and pandas. pandas is only used
where it's convenient (small dataframes, chart data, the test fixtures).

### Charts: matplotlib
Ubiquitous, dependency-light, renders straight to PNG which I base64-embed so the HTML report is a
single self-contained file (no asset folder, emails/opens anywhere).

### Report: hand-written HTML (no framework)
The brief says depth of analysis matters more than flashy UI. A templated HTML string with embedded
base64 charts is portable, diffable, and has zero runtime deps. No Flask/Streamlit/Dash needed.

### Tests: stdlib `unittest` (not pytest)
The brief said to **ask before adding dependencies beyond pandas/pyarrow/duckdb/matplotlib.**
`unittest` is in the standard library, so I get real tests without violating that constraint.

**Total dependency list: duckdb, pandas, pyarrow, matplotlib, requests.** Deliberately tiny.

---

## 3. Pipeline architecture — six independent, re-runnable stages

```
download → profile → etl → compare → metrics → report     (+ tests, + run.sh wraps all)
```

Each stage is its own module you can run with `python -m src.<stage>`. **Why decoupled stages?**
- **Determinism & re-runnability:** the brief demands "rerun from raw files to report with one
  command." Each stage reads its inputs and writes its outputs; rerunning any stage is idempotent.
- **Debuggability:** when I was iterating on archetype detection, I reran only `compare` in ~20 s
  instead of redoing the whole thing.
- **Separation of concerns:** load/clean (etl) is separate from *interpreting* the data (compare),
  which is separate from *summarizing* (metrics) and *presenting* (report). Cleaning decisions and
  comparison decisions are both analysis decisions, but they're different kinds.

**Why this exact order:** Profiling *must* come first because everything else depends on knowing the
real structure (the brief calls this out, and it's where I found the issues live in keys/rows/values,
not the schema). ETL turns raw into typed/clean. Compare detects. Metrics rolls up. Report presents.

---

## 4. File-by-file: what it does and the non-obvious decisions

### `src/download.py`
Streams the 5 public CMS files to `data/raw/old/` (chunked, skips files already present →
idempotent). Verified the real CMS URLs by scraping the download page rather than guessing
(my first guessed URLs 404'd).

**The thing to be ready to explain:** the new-system zip is served through a **Salesforce Lightning
(Aura) content-distribution flow** — the link returns an HTML page that POSTs a form, then a
password page, then a JavaScript app that fetches the bytes via an in-browser RPC. I reproduced the
GET→POST→password handshake with a `requests.Session`, confirmed the password works, but the final
download needs the JS framework, so a plain HTTP client can't finish it. **Decision: fail
gracefully** — detect that we got HTML not a ZIP, delete the junk, and print exact manual
instructions. This is the honest engineering call: don't ship a brittle scraper that breaks; document
the one manual step. (I tested several direct endpoints — `/sfc/ld/`, `servlet.shepherd/...` — all
returned HTML, confirming it.)

### `src/profile.py` — Phase 0 (do not skip)
Profiles **both** systems without assuming anything:
- **Raw byte sniff:** encoding, UTF-8/UTF-16 BOM, CRLF vs LF, delimiter (via `csv.Sniffer`), and a
  header heuristic. This catches *structural* plants (mojibake, BOM, delimiter swaps) that would
  corrupt a naive load.
- **`SUMMARIZE`** (a DuckDB one-pass profiler) gives per-column count, null %, approximate distinct,
  min/max in a single scan — fast enough for the 142-column carrier files.
- **Exact key diagnostics** for `DESYNPUF_ID` / `CLM_ID`: uniqueness, nulls, format-regex
  conformance, whitespace, lowercase contamination, scientific-notation rendering, length spread.
- **OLD↔NEW schema diff:** matches each new file to its best-overlap old table and lists added /
  missing columns.

**Decision to explain — why `all_varchar=true` on load:** I read every column as text during
profiling (and ETL) so DuckDB's type sniffer doesn't silently coerce or reject a planted bad value.
I want to *measure* the corruption, not have the loader hide it. I apply casts explicitly afterward.

**A bug I caught and fixed (good to mention — shows rigor):** my first scientific-notation check
flagged 98 valid beneficiary IDs because hex IDs containing an `E` (e.g. `00013D2EFD8E45D1`)
accidentally cast to a float. I tightened the regex to require a decimal point + exponent
(`^[0-9]*\.?[0-9]+[eE][+-]?[0-9]+$`) so it only fires on genuine float renderings — a false-positive
I removed before it could mislead the analysis.

### `src/schema.py` — shared definitions
Centralizes file paths, the beneficiary column groups (demographic / chronic / coverage / money),
and the carrier line-column logic. Two helpers worth knowing:
- `sum_money_expr(prefix)` builds the SQL to sum `LINE_<prefix>_1..13` with each cell cast to
  `DECIMAL(12,2)` and unparseable/empty → 0. This is how claim-level money is derived.
- `parse_date_expr(col)` turns `YYYYMMDD` text into a `DATE`, NULL if impossible.

**Why a shared module:** etl and compare must agree on grain and on how money is derived. DRY
prevents the two from drifting (a real source of reconciliation bugs).

### `src/etl.py` — Phase 1 (load + clean, non-destructively)
Builds 4 typed tables in `data/warehouse.duckdb`:
- `old_bene` / `new_bene` — 3 years unioned, with a `year` column.
- `old_claim` / `new_claim` — carrier at **claim grain** with derived money aggregates.

**Decisions to explain:**
1. **Non-destructive cleaning.** Where I transform a value, I keep the raw alongside the clean:
   `bene_birth_dt_raw` + `bene_birth_dt`, `clm_from_dt_raw` + `clm_from_dt`, plus boolean flags
   (`bene_id_valid`, `clm_from_dt_unparseable`). **Why:** "cleaning decisions ARE analysis
   decisions." If I silently parsed and dropped a bad date, I'd destroy evidence of a planted error.
2. **Never silently coerce.** Unparseable dates/money become NULL **and a counted flag**, not a
   dropped row. The ETL even prints a parse-quality summary (465 bad dates, 4,737 bad IDs).
3. **Claim grain, not line grain.** The carrier file is 142 columns wide = 13 line items. I collapse
   to one row per claim with five money aggregates (payment, allowed, deductible, coinsurance,
   primary-payer) + `n_lines` + the 8 claim-level diagnosis codes. **Why:** the headline metric is
   "claims whose payments don't match," which is a claim-level question; claim grain keeps the
   warehouse lean (~640 MB) and the joins fast. Line-level detail is available on demand for evidence.
4. **`DECIMAL`, never float, for money** (see §5).
5. **Deterministic rebuild:** the warehouse is dropped and recreated each run (~12 s).
6. **`source_file` provenance** stamped on every row (the new-system file it came from), so the
   evidence CSVs and the by-file trend slice are traceable.

### `src/compare.py` — Phase 2 (the analytical heart)
Each *named check* persists a result table (for the report), writes an evidence CSV, and adds a row
to `_summary.csv`. The checks:
- **A. Structural:** beneficiary reconciliation (with ZZ recovery), claim reconciliation
  (matched/missing/phantom + duplicate keys), phantom-claims-on-invalid-bene.
- **B. Field-level:** beneficiary per-field scorecard + which beneficiaries changed; claim payment
  mismatch + per-money-field scorecard; date corruption.
- **C. Trends:** payment delta by year, by state, by source file; payment-error **archetype**
  classification.

The two cleverest pieces — payload recovery and archetypes — get their own section (§5).

### `src/metrics.py` — Phase 3 (roll-up + the headline)
Computes match rates and the **cutover accuracy assessment**. The key formula:

```
dollars misdirected on cutover =
    gross |payment delta| on mis-paid matched claims   ($158,436)
  + total NEW payment on phantom (fabricated) claims    ($2,246,042)
  + total OLD payment on dropped claims                 ($0 — none dropped)
  = $2,404,478
claims paying incorrectly = mis-paid matched (14,866) + phantom (4,777) = 19,643 = 0.41%
```

**Why include phantom-claim payment in dollars-at-risk:** a fabricated claim that the new system
would pay is money out the door for a claim that shouldn't exist — that's the biggest real exposure
($2.25M), even though it's "only" 4,777 claims.

### `src/report.py` — Phase 4
Reads metrics + evidence CSVs, renders matplotlib charts to base64, and writes a single
self-contained `output/report.html`: executive summary (KPIs), top-5 findings in plain English,
charts, archetype + scorecard tables, the by-file/by-year/by-state trends, the reconciliation
accounting table, methodology, and an implications/cutover section. Screenshots via headless Chrome.

---

## 5. The hard/clever decisions — be ready to defend these

### (a) Money as `DECIMAL`, compared with exact equality
**Why:** floating-point can't represent values like `0.10` exactly, so summing 13 float line amounts
would produce phantom penny differences (`100.00000000001 ≠ 100.0`) that look like discrepancies but
are artifacts of the representation. By casting every line cell to `DECIMAL(12,2)` and summing in
fixed-point, the comparison is exact and trustworthy. I compare with `IS DISTINCT FROM` (null-safe
equality), documented as a $0.00 tolerance. If asked "why not a small epsilon tolerance?" — because
the values are genuinely 2-decimal currency, so exact equality is correct and avoids hiding a real
1-cent plant.

### (b) Deriving claim payment = sum of the 13 `LINE_NCH_PMT_AMT_*` columns
**Why:** DE-SynPUF carrier claims have **no claim-level payment column** — payment is recorded per
line item (up to 13 per claim). The headline metric "claims whose payments don't match" requires a
claim-level number, so I sum the line NCH payment amounts. This is a modeling decision I can defend
from the CMS data dictionary, and it's centralized in `schema.sum_money_expr` so etl and compare
agree. (Inpatient/outpatient files *do* have `CLM_PMT_AMT`; carrier doesn't — a detail that shows you
read the schema.)

### (c) The `ZZ` ID-mutation reconciliation — the centerpiece
**What I observed:** in each beneficiary file, ~53 `DESYNPUF_ID`s (159 across 3 years) were replaced
with `ZZ` + 14 random hex chars. Row counts stayed identical, so naively it looks like "49 records
dropped and 49 new records appeared."

**The investigation (this is a great story to tell):** I hypothesized the mutation just replaced the
first 2 characters, so the original should be recoverable from the last 14. **I tested it and it
returned zero matches** — the new ID is *not* derived from the old one; the 14-hex tail is random.
I then tested whether each `ZZ` row was the *same beneficiary* by joining on **all 31 non-ID
columns** (birth date, sex, race, state, chronic flags, coverage, money). **All 49/49 matched
exactly.** So the record is intact; only the key was overwritten with a random value.

**The decision:** recover identity by a **payload fingerprint** (full non-ID match), not by string
manipulation. Then count it as a real discrepancy (key integrity is broken — this would shatter
downstream joins) **but reconcile it** so one mutated record isn't double-counted as a drop + a
fabrication. Result: 159 recovered, **0 true missing, 0 true phantom**, and the accounting ties out.

**Why this matters for the interview:** it directly demonstrates the "reconcile before you count"
principle, it shows I disproved my own first hypothesis with data instead of assuming, and it's the
difference between a correct answer and an answer that's off by hundreds of records.

The user-facing choice you made: "recover via the 14-char suffix" — I implemented the *more rigorous*
version (payload fingerprint) once the suffix hypothesis was disproven, and documented why. Be ready
to say: "suffix recovery was the plan, but the data showed the suffix is random, so payload matching
is the correct mechanism — and it's actually stronger because it's an exact 31-field match."

**How I know it's the same person, not a coincidence:** the join of 49 orphaned-old against 49
orphaned-new returned exactly 49 pairs — a clean 1-to-1 with no fan-out. If the 31-field fingerprint
weren't unique, one old record would have matched 2+ new records and I'd have gotten more than 49 rows.
The payload includes a day-precision birth date, state+county, and nine dollar amounts with cents, so
a collision between two genuinely different people is effectively impossible — and the 1:1 result
proves it empirically.

### (d) Payment-error archetype classification
Rather than report "14,866 claims differ," I classified each mis-paid claim by *pattern*, because
the brief weights trend/pattern analysis as the differentiator:
- `scale_0.90x` (exact 10% haircut): 6,041 claims, −$57,185 — a systematic underpayment rule.
- `zeroed_to_$0`: 466 claims, −$47,410 — highest per-claim impact ($10–$1,520 → $0).
- `phantom_pay_on_$0_claim`: 1,089 (old $0 → new positive).
- `fixed_±$5`: 2,353 flat offsets.
- `scale_1.10x`: 271 (10% overpay).
- `other`: 4,646 residual.

I detect these with a SQL `CASE` on the new/old ratio and the delta. **Why archetypes:** they turn a
number into a *diagnosis* — "the new system applies a 10% haircut and zeros some claims" is
actionable; "14,866 differ" is not. (I first lumped 7,465 into "other," then decomposed it when I saw
the zeroing pattern in the samples — worth mentioning as iterative analysis.) The `CASE` is top-down,
so a `$50→$55` claim that satisfies both "×1.1" and "+$5" is classed as the multiplicative one; I keep
an explicit `other` bucket rather than forcing ambiguous claims into a pattern.

### (e) Reconciliation accounting that ties out
For both entities I assert `matched + recovered + missing + phantom = source totals` and print it.
This is the integrity check that proves I didn't lose or invent records. If a reviewer asks "how do
you know your counts are right?" — this is the answer.

### (f) Counts vs rates on the trend slices
The by-state and by-year slices include both raw counts *and* a `pct_mispaid` rate. Raw counts track
population size (big states/years have more errors simply because they have more claims). Normalized
to a rate, every state and every year is hit at a flat ~0.31% — so the corruption is **not** targeted
by geography or time. Combined with the even 1A/1B file split, the corruption is **content-based at a
fixed rate**, not concentrated in any structural slice. (Always pull the *dimension* — state, year —
from the trusted OLD side, so a corrupted new date can't pollute the buckets.)

---

## 6. The findings — how each was discovered and the numbers

| # | Finding | How I found it | Quantified |
|---|---|---|---|
| F1 | Beneficiary `ZZ` ID mutation | ID overlap < row count → investigated unmatched sets → payload match | 159 IDs, recovered 1:1 |
| F2 | Phantom carrier claims | `FULL OUTER JOIN` on CLM_ID; new-only set | 4,777 (0 dropped), $2.25M payment |
| F3 | Impossible dates | `TRY_STRPTIME` NULLs + raw min/max showed `20231332` | 465 claims, all month=13 day=32 |
| F4 | Payment tampering | claim-grain payment compare + ratio/delta archetypes | 14,866 claims, net −$119,556 |
| F5 | Beneficiary field edits | per-field `IS DISTINCT FROM` on matched pairs | 502 records, mostly birth dates |

**Trends:** payment loss is spread fairly evenly across 2008 (−$44.7K) / 2009 (−$46.4K) / 2010
(−$28.5K), and across states and files — all at a flat ~0.31% rate. Direction skews to underpayment
(11,584 under vs 3,282 over), consistent with a deliberate cost-suppression-style corruption.

**Headline:** 0.41% of claims would pay incorrectly; **$2.40M misdirected**; beneficiary accuracy
99.85%, claim payment match rate 99.69%. Verdict: **not ready for cutover** — phantom claims and the
0.90×/zeroing plants directly misdirect payment.

---

## 7. Likely interview questions — and your answers

**Q: Why DuckDB over pandas/SQLite/Spark?**
A: Embedded + columnar + fast CSV + SQL, zero setup, handles 2.5 GB out-of-core in seconds. pandas
would need manual chunking; SQLite is row-oriented and slow at this width; Spark is overkill and adds
infra. (Details in §2.)

**Q: How do you avoid double-counting the corrupted IDs?**
A: I reconcile before counting — payload-fingerprint the `ZZ` records back to their originals, count
them as one key-integrity discrepancy, and verify `matched+recovered+missing+phantom = totals`. (§5c)

**Q: Since no ID matched, how do you know it's the same record?**
A: I match on the 31 non-ID columns; the join returns exactly 49↔49 with no fan-out, which proves the
fingerprint is unique. A day-precision birth date + county + nine dollar amounts makes a collision
between two different people effectively impossible. (§5c)

**Q: Why is there no `CLM_PMT_AMT`? How do you get claim payment?**
A: Carrier claims store money per line item; I sum the 13 `LINE_NCH_PMT_AMT` columns as DECIMAL. (§5b)

**Q: Why DECIMAL instead of float for money?**
A: Floats can't represent cents exactly; summing 13 floats manufactures penny diffs. DECIMAL +
fixed-point + exact equality avoids false positives without hiding real ones. (§5a)

**Q: What's your tolerance for payment comparison?**
A: $0.00 — exact. The data is genuinely 2-dp currency, so any difference is real. A tolerance would
risk masking a deliberate small-offset plant (and indeed there's a ±$5 plant).

**Q: How did you handle bad dates — did you drop them?**
A: Never dropped. Parsed non-destructively; unparseable values are flagged and counted (465). They're
likely intentional plants, so dropping them would destroy the finding.

**Q: How do you know the 2010 file is really Sample 1? (It's named `sample_20`.)**
A: CMS publishes it under a misleading name. I verified by intersecting its `DESYNPUF_ID`s with the
2008 Sample-1 beneficiaries — all 112,754 overlap — confirming it's the right file.

**Q: Are the errors concentrated anywhere (state / year / file)?**
A: No. Raw counts track population, but normalized to a rate it's a flat ~0.31% everywhere, and the
1A/1B file split is even — so the corruption is content-based at a fixed rate, not targeted. (§5f)

**Q: How big is this and how long does it run?**
A: ~2.5 GB raw CSV, 4.7M carrier claims. End-to-end ~1–2 minutes after data is present; ETL ~12 s,
each carrier scan ~1 s.

**Q: How would you scale this to production / bigger data?**
A: DuckDB scales to tens of GB on one machine; beyond that I'd push the same SQL to a warehouse
(BigQuery/Snowflake/MotherDuck) unchanged, partition the carrier data by year, and run the checks
incrementally. The logic is portable because it's plain SQL.

**Q: What would you do with more time?**
A: Line-level (not just claim-level) payment diffing to pinpoint *which* line changed; NPI/HCPCS/ICD-9
code-set validation against reference vocabularies; statistical anomaly detection instead of
hand-written archetypes; a proper data-quality framework (e.g. assertions) and CI; and re-attributing
phantom claims to see if any are duplicates of real claims under a mutated key.

**Q: What are the limitations / what might be wrong?**
A: (1) Payload recovery assumes a mutated record wasn't *also* value-edited — here all 159 matched
exactly, but if both happened, that record would fall back to missing+phantom (conservative, not
wrong). (2) Claim grain hides which specific line item changed. (3) The archetype `CASE` is rule-based
and could miss an exotic pattern (caught in `other`). (4) The new-system download is manual.

**Q: Why these specific archetypes?**
A: They emerged from the data — I looked at the ratio (new/old) and delta distributions of the
differing claims and saw exact clusters at 0.90×, new=0, ±$5, 1.10×. The `CASE` encodes what the data
showed, not what I assumed.

**Q: How is this reproducible/deterministic?**
A: Six idempotent stages, warehouse rebuilt from raw each run, one command (`run.sh`), and a clean
rebuild produces identical numbers (I verified). Evidence CSVs let anyone re-check the raw rows.

---

## 8. The 60-second verbal summary (memorize this)

> "I treated it as a reconciliation problem, not a file diff. First I profiled both systems without
> assuming anything — schema matched, so the issues live in keys, rows, and values. I loaded both
> into DuckDB with typed, non-destructive cleaning (raw kept alongside clean, money as DECIMAL,
> bad dates flagged not dropped), deriving claim payment as the sum of the 13 line columns. Then I
> ran named comparison checks, the key one being reconciling 159 `ZZ`-corrupted beneficiary IDs back
> to their originals by a full-payload fingerprint — which stops them double-counting as drops plus
> fabrications. I found five plant classes: 4,777 phantom claims carrying $2.25M, 14,866 mis-paid
> claims with a clean 10%-haircut and zeroing pattern, 159 corrupted keys, 465 impossible dates, and
> 502 edited beneficiary records. Bottom line: 0.41% of claims would pay incorrectly, $2.4M
> misdirected — not ready for cutover. Everything's reproducible from raw with one command, the
> accounting ties out exactly, and each finding has an evidence CSV."

---

## 9. Things you personally need to own before the interview

- You'll be asked to **explain a piece of code on screen.** Be comfortable reading the
  `reconcile_bene` CTE in `compare.py` (exact → unmatched → payload-recovered → still-missing →
  truly-phantom) and `sum_money_expr` in `schema.py`.
- Be ready to **run it live**: `python -m src.compare` then open a CSV in `output/discrepancies/`.
- Know the **five findings and their headline numbers** cold (table in §6).
- Be honest about the **manual download step** and the **limitations in §7** — owning trade-offs
  reads as senior; pretending there are none reads as junior.

---

## 10. The evidence CSVs (output/discrepancies/) — what each one is

| File | What it is | Key talking point |
|---|---|---|
| `_summary.csv` | Master scorecard: every check, level, count, $ impact | The one-screen overview of all findings |
| `bene_id_mutation_recovered.csv` | The 159 `ZZ`-corrupted IDs paired to their real ID | Proof of the payload-fingerprint recovery |
| `bene_missing_or_phantom.csv` | **Empty by design** — genuine drops/fabrications | Empty = corruption was pure key mutation, nothing truly added/removed |
| `bene_field_scorecard.csv` | Per-field beneficiary match rate | Birth date most-tampered (178); shows which fields hit |
| `bene_field_mismatches.csv` | Row-level beneficiary value edits (old vs new) | The raw evidence behind the 502 edited records |
| `claim_phantom_sample.csv` | The 4,777 fabricated claims (full rows) | $2.25M; ride on ZZ benes; `000…` vs real `887…` CLM_IDs |
| `claim_payment_archetypes.csv` | The 14,866 mispaid claims bucketed by pattern | Use this for **proportions** (0.90× dominates) |
| `claim_payment_mismatch_sample.csv` | Row-level mispaid claims, worst-$ first | Spot-check file; magnitude-biased, NOT for proportions |
| `claim_money_field_scorecard.csv` | Which money fields differ (pmt/deductible/etc.) | Tampering hit deductible (1,934) & primary-payer (1,913) too |
| `claim_date_corruption_sample.csv` | The 465 impossible-date claims | All exactly `20231332`; from-date only, thru untouched |
| `claim_payment_by_year.csv` | Payment errors per year + rate | Flat ~0.31% → not time-targeted |
| `claim_payment_by_state.csv` | Payment errors per state + rate | Flat ~0.31% → not state-targeted (counts track population) |
| `discrepancies_by_source_file.csv` | Every class × source file | Even 1A/1B split → content-based, not file-based |
