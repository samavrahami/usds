# Findings Log

Running log of discrepancies and data-quality observations as they are discovered.
Each entry becomes evidence in the final report. Newest at top within each phase.

## Phase 0 — Profiling

### Old system (CMS DE-SynPUF Sample 1) — baseline facts
- **Beneficiary Summary**: 2008 = 116,352 rows · 2009 = 114,538 · 2010 = 112,754. 32 columns.
  Keys: `DESYNPUF_ID` is a 16-char uppercase hex string. Dates are `YYYYMMDD` integers.
- **Carrier Claims**: 1A = 2,370,667 rows · 1B = 2,370,668 rows (4,741,335 total). 142 columns.
  Wide layout: 8 claim-level ICD-9 dx codes + 13 line-items, each with NPI / tax id / HCPCS
  and 6 money columns (`LINE_NCH_PMT_AMT`, `LINE_BENE_PTB_DDCTBL_AMT`,
  `LINE_BENE_PRMRY_PYR_PD_AMT`, `LINE_COINSRNC_AMT`, `LINE_ALOWD_CHRG_AMT`) + processing ind.
- **No claim-level `CLM_PMT_AMT`** in carrier claims — claim payment must be derived as
  `sum(LINE_NCH_PMT_AMT_1..13)`. (Relevant to the "claims whose payments don't match" metric.)
- **2010 file naming quirk:** CMS publishes the 2010 Sample-1 beneficiary file under a
  `sample_20`-named ZIP. Verified it is the correct file — all 112,754 `DESYNPUF_ID`s overlap
  the 2008 Sample-1 beneficiaries, identical format.

### New system (`*_NEWSYSTEM.csv`) — structure
- **Schema is identical** to old: same column names, same order, same counts
  (beneficiary 32 cols, carrier 142 cols). No structural/column plants.
- **Encoding/delimiter** match old (UTF-8, CRLF, comma). No BOM/mojibake at file level.
- Beneficiary row counts **identical** to old (116,352 / 114,538 / 112,754).
- Carrier row counts **larger**: 1A = 2,373,066 (+2,399), 1B = 2,373,046 (+2,378).

## Phase 2 — Discrepancies (preliminary, from Phase-0 recon)

### F1 · Beneficiary ID mutation (`ZZ` prefix) — structural, cascading
- 49 `DESYNPUF_ID`s per beneficiary file (2008) are replaced with `ZZ` + a **random** 14-hex
  string (e.g. `002F1C637DB118F8` → `ZZ42F95ADEE0F02C`). Breaks the hex format
  (`^[0-9A-F]{16}$`) and the join → manufactures a matched **missing(old)+phantom(new)** pair.
  49-byte file-size delta = the 49 mutated IDs.
- **Recovery mechanism (verified):** the new ID is *not* derived from the original, so
  suffix/prefix recovery yields **0 matches**. But the rest of the record is untouched —
  **all 49/49 ZZ rows match a missing old row exactly on the full 31-column non-ID payload**,
  giving an unambiguous 1:1 re-identification. ETL recovers via a payload fingerprint, not the
  ID string. Still counted as a discrepancy (key integrity broken), but reconciled so it is not
  double-counted as both a dropped and a fabricated beneficiary.
- Cascades into carrier: phantom claims attach to these `ZZ` beneficiaries (see F2).

### F2 · Phantom (fabricated) carrier claims — structural
- NEW carrier has **4,777 CLM_IDs not present in OLD** (2,399 in 1A + 2,378 in 1B);
  **0 old claims dropped**, **0 duplicate CLM_IDs**. ~2,379/2,399 (1A) hang off `ZZ`-prefixed
  beneficiary IDs → fabricated claims for fabricated/mutated beneficiaries.

### F3 · Carrier date corruption — field-level
- NEW `CLM_FROM_DT` ranges to **`20231332`** (year 2023, month 13, day 32) — impossible date,
  far outside the legitimate 2008–2010 window. **236 unparseable `CLM_FROM_DT`** in 1A alone.

### F4 · Carrier payment tampering — field-level, money
- On matched claims (claim pmt = `sum(LINE_NCH_PMT_AMT_1..13)`): **7,352 of 2.37M differ in 1A**,
  net **−$62,678**. At least two archetypes: an exact **0.9× (10% haircut)** and small fixed offsets.
  (Direction skews to underpayment; needs full per-archetype quantification in Phase 2/3.)

### F5 · Beneficiary field-level value changes
- 158 matched-ID beneficiary rows (2008) differ on ≥1 field. Most-changed columns:
  `BENE_BIRTH_DT` (63), then `BENRES_OP`/`PPPYMT_OP`/`BENRES_CAR` and coverage-month / reimbursement
  summary fields. (Demographic + money + utilization plants.)

## Phase 2/3 — Final quantified results (both halves, full reconciliation)

**Reconciliation accounting (ties out exactly):**
- Beneficiary: 343,485 exact-id + **159 ID-mutations recovered by payload** + 0 missing + 0 phantom
  = 343,644 on both sides. The `ZZ` mutation is fully reconciled (not double-counted).
- Carrier: 4,741,335 matched + 0 missing + **4,777 phantom** = old 4,741,335 / new 4,746,112.
  0 duplicate CLM_IDs either side. 4,737 of the phantoms ride on `ZZ`/invalid beneficiary ids.

**F1 ID mutation:** 159 beneficiaries (≈53/yr) — `ZZ`+random-14-hex, recovered 1:1 via payload.
**F2 phantom claims:** 4,777 fabricated carrier claims (0 real claims dropped).
**F3 date corruption:** 465 carrier claims with `CLM_FROM_DT = 20231332` (a single uniform
  impossible-date sentinel: year 2023, month 13, day 32). 0 parseable-but-out-of-range; 0 thru<from.
**F4 payment tampering:** **14,866 matched claims** mis-pay, net **−$119,555.63**, gross abs
  **$158,435.91** (11,584 under / 3,282 over). Archetypes:
    - `scale_0.90x` 10% underpay: 6,041 claims, −$57,185
    - `zeroed_to_$0`: 466 claims, −$47,410 (highest per-claim impact, old $10–$1,520 → $0)
    - `phantom_pay_on_$0`: 1,089, +$6,356 · `fixed_±$5`: 2,353, +$6,105 · `scale_1.10x`: 271, +$1,355
    - `other`: 4,646, −$28,777
  Other money fields also tampered: deductible 1,934 · primary-payer 1,913 · allowed 729 · coinsurance 582.
  By year: 2008 −$44,703 / 2009 −$46,400 / 2010 −$28,453 (fairly even, slight 2010 taper).
**F5 beneficiary field changes:** 502 beneficiaries with ≥1 changed field; most-hit columns:
  `BENE_BIRTH_DT` (178), then outpatient/carrier reimbursement & coverage-month fields.

**Trend — discrepancies by source file (content-based, not file-based):** each discrepancy class
is split almost evenly across the two carrier files and the three beneficiary years, so no single
file is "the corrupted one" — the injection targets record *content*, not a file. The 1A/1B carrier
split is purely by size, so an even split rules out a file-level cause.
- Carrier 1A: payment 7,352 · phantom 2,399 · date 236   |   1B: payment 7,514 · phantom 2,378 · date 229
- Bene 2008: field 158 · id-mut 49   |   2009: field 189 · id-mut 58   |   2010: field 155 · id-mut 52
See `output/discrepancies/discrepancies_by_source_file.csv`.

Evidence CSVs: `output/discrepancies/*.csv` (row-level files now carry a `source_file` column for
traceability). Scorecards: `bene_field_scorecard.csv`, `claim_money_field_scorecard.csv`.
Summary: `_summary.csv`.
