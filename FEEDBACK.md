# Feedback



## Duration

~5 hours, in line with the stated 4–6 hour target. Roughly:
- ~0.5 h — data acquisition (CMS downloads + working through the Salesforce password flow for the new zip)
- ~1.0 h — Phase 0 profiling of both systems and reconnaissance of the planted issues
- ~1.5 h — ETL + discrepancy-detection logic (including the ID-mutation reconciliation)
- ~1.0 h — metrics, archetype analysis, and the HTML report
- ~1.0 h — tests, SQL files, documentation, and verification

## Feedback on the assignment

This is a strong, realistic take-home. What I liked:

- **It rewards profiling discipline.** The injected issues live in several layers — keys (the `ZZ`
  ID mutation), completeness (phantom claims), and values (payment scaling, zeroing, date corruption).
  Anyone who jumps straight to a naive `JOIN ... WHERE a <> b` will both miss issues and over-count
  them (the mutated IDs masquerade as simultaneous "dropped" and "fabricated" records). Forcing a
  profile-first, reconcile-before-counting approach is exactly the right instinct to test.
- **The DE-SynPUF schema is a good choice.** The wide carrier layout (13 line items, no claim-level
  payment column) means candidates have to actually read the data dictionary and make a defensible
  modeling decision (deriving claim payment as the sum of line NCH amounts) rather than reading a
  column off the top.
- **Open-ended medium.** Letting candidates choose the output format surfaces judgment about
  communicating to a non-technical decision-maker (here: a cutover go/no-go with a dollar figure).

Friction points / suggestions:

- **The new-system download is brittle.** The Salesforce content-distribution link is served through
  an in-browser Lightning/Aura flow that can't be scripted with a normal HTTP client, so the
  "download the data" step can't be fully automated and breaks pure-CLI reproducibility. A plain
  signed S3/HTTPS link (still password-zipped if desired) would remove this snag.
- **A couple of CMS link quirks** could trip people up: the 2010 Sample-1 beneficiary file is
  published under a `sample_20`-named ZIP, and the carrier claims live on a different host. Worth a
  one-line note in the prompt, or it costs candidates time chasing 404s.
- **Clarify expectations on grain/scale.** The carrier files are ~4.7M rows / 2.5 GB; a hint that a
  columnar engine (DuckDB/Polars) is fine and that pandas-in-memory is not required would help
  candidates spend their time on analysis rather than memory plumbing.

## How my expertise fits

 This task sits squarely in the data-engineering work I do: building
trustworthy ETL, reconciling two sources of record, and turning messy discrepancies into a clear,
quantified, decision-ready narrative. Specific things I leaned on here:

- **Reconciliation rigor** — insisting that `matched + recovered + missing + phantom` ties back to
  the source totals, and re-identifying mutated keys by payload rather than letting them double-count.
- **Non-destructive, auditable cleaning** — preserving raw values, flagging (not dropping)
  unparseable plants, and using DECIMAL money to avoid manufacturing false penny diffs.
- **Pattern detection** — decomposing 14,866 payment discrepancies into clean systematic archetypes
  (10% haircut, zeroing, fixed offsets) so the "why," not just the "how many," is visible.
- **Communicating for a decision** — framing the result as a cutover go/no-go with a dollar figure
  and a block-vs-cosmetic split, backed by reproducible evidence CSVs.

## Suggestions for evaluating candidates

- **Ask for the reconciliation accounting**, not just discrepancy counts. Whether a candidate noticed
  that the mutated IDs create paired missing/phantom records — and reconciled them — is a sharp
  signal that separates careful from superficial work.
- **Probe the modeling decision** on claim payment (sum of line columns) and the money/decimal and
  date-handling choices; these are where quiet correctness bugs hide.
- **Weight the trend/archetype analysis.** Counting mismatches is table stakes; characterizing them
  (systematic vs random, over- vs under-payment, magnitude patterns) is the differentiator and maps
  directly to how you'd actually triage a failing system migration.
