"""
profile.py — Phase 0 data profiling of BOTH source systems.

The cardinal rule of this exercise: do NOT assume the new system's files match
the CMS originals in schema, encoding, delimiter, header, grain, or row count.
The injected issues may live in the *structure* itself, not just the values.
So this profiler *discovers* structure rather than asserting it, and prints
old-vs-new schema diffs so structural plants surface before any ETL is written.

What it does for every tabular file found under data/raw/{old,new}:
  * raw byte sniff: encoding / BOM, newline style, detected delimiter, header row
  * row count + column list + inferred dtypes (via DuckDB's CSV sniffer)
  * per-column null counts, distinct counts, and min/max or sample values
  * key-field diagnostics for DESYNPUF_ID and CLM_ID when present:
      uniqueness, nulls, length distribution, regex-format conformance,
      leading/trailing whitespace, lowercase contamination, scientific notation
  * an OLD-vs-NEW schema comparison (columns added / missing / common)

Output: output/profile_notes.md  (human-readable Phase-0 evidence)

Usage:
    python -m src.profile
"""
from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
RAW_OLD = ROOT / "data" / "raw" / "old"
RAW_NEW = ROOT / "data" / "raw" / "new"
OUT = ROOT / "output" / "profile_notes.md"

KEY_FIELDS = ("DESYNPUF_ID", "CLM_ID")
# DE-SynPUF canonical formats (from the OLD data): 16-char uppercase hex-ish
# beneficiary id; 15-digit numeric claim id. Used only to *measure* drift.
RE_DESYNPUF = re.compile(r"^[0-9A-F]{16}$")
RE_CLM_ID = re.compile(r"^[0-9]{15}$")

TABULAR_EXTS = {".csv", ".txt", ".tsv", ".dat"}
SAMPLE_BYTES = 64 * 1024


# --------------------------------------------------------------------------- #
# Raw byte-level sniffing (catches BOM / encoding / delimiter plants)
# --------------------------------------------------------------------------- #
def sniff_raw(path: Path) -> dict:
    with open(path, "rb") as fh:
        head = fh.read(SAMPLE_BYTES)
    info: dict = {"size_bytes": path.stat().st_size}

    # BOM / encoding
    if head.startswith(b"\xef\xbb\xbf"):
        info["bom"] = "UTF-8 BOM"
        head_txt = head[3:]
    elif head.startswith(b"\xff\xfe") or head.startswith(b"\xfe\xff"):
        info["bom"] = "UTF-16 BOM"
        head_txt = head
    else:
        info["bom"] = "none"
        head_txt = head

    # decodability
    try:
        text = head_txt.decode("utf-8")
        info["encoding"] = "utf-8 (clean)"
    except UnicodeDecodeError:
        text = head_txt.decode("latin-1")
        info["encoding"] = "NOT valid utf-8 (decoded as latin-1) — possible mojibake/binary"

    # newline style
    if "\r\n" in text:
        info["newline"] = "CRLF (\\r\\n)"
    elif "\r" in text:
        info["newline"] = "CR (\\r)"
    else:
        info["newline"] = "LF (\\n)"

    # delimiter sniff on the first non-empty line
    first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t|;")
        info["delimiter"] = repr(dialect.delimiter)
    except csv.Error:
        # fall back to whichever candidate appears most in line 1
        counts = {d: first_line.count(d) for d in (",", "\t", "|", ";")}
        info["delimiter"] = repr(max(counts, key=counts.get)) + " (heuristic)"

    # header heuristic: does line 1 look like names (non-numeric tokens)?
    delim = info["delimiter"].strip("'\"").replace("(heuristic)", "").strip() or ","
    tokens = [t.strip().strip('"') for t in first_line.split(delim if delim != "\\t" else "\t")]
    nonnum = sum(1 for t in tokens if t and not re.match(r"^-?\d+(\.\d+)?$", t))
    info["has_header_guess"] = "yes" if tokens and nonnum / max(len(tokens), 1) > 0.6 else "uncertain"
    info["first_line_preview"] = first_line[:160]
    return info


# --------------------------------------------------------------------------- #
# Structured profiling via DuckDB
# --------------------------------------------------------------------------- #
def _read_rel(con: duckdb.DuckDBPyConnection, path: Path):
    """Return a DuckDB relation over the file using the auto CSV sniffer.
    all_varchar=true keeps raw text so we measure plants, not DuckDB's coercions."""
    p = str(path).replace("'", "''")
    return con.sql(
        f"SELECT * FROM read_csv_auto('{p}', all_varchar=true, sample_size=200000)"
    )


def profile_columns(con, path: Path) -> dict:
    """One-pass column profile via DuckDB SUMMARIZE.

    SUMMARIZE returns count, null_percentage, approx_unique (HyperLogLog), and
    min/max per column in a single scan — fast enough for the 142-column, 2.4M-row
    carrier files (~11s). `approx_unique` is approximate by design; exact distinct
    counts for the *key* columns come from profile_keys(), which is what matters
    for uniqueness claims.
    """
    p = str(path).replace("'", "''")
    summ = con.sql(
        f"SUMMARIZE SELECT * FROM read_csv_auto('{p}', all_varchar=true, sample_size=200000)"
    ).df()
    cols = summ["column_name"].tolist()
    n = int(summ["count"].iloc[0]) if len(summ) else 0
    col_stats = [
        {"name": r["column_name"],
         "null_pct": float(r["null_percentage"] or 0),
         "distinct": int(r["approx_unique"]) if r["approx_unique"] == r["approx_unique"] else 0,
         "min": r["min"], "max": r["max"]}
        for _, r in summ.iterrows()
    ]
    return {"row_count": n, "columns": cols, "col_stats": col_stats}


def profile_keys(con, path: Path) -> dict:
    rel = _read_rel(con, path)
    cols = set(rel.columns)
    con.register("t", rel)
    out: dict = {}
    for key in KEY_FIELDS:
        if key not in cols:
            continue
        kk = key.replace('"', '""')
        total, nonnull, distinct = con.sql(
            f'SELECT count(*), count("{kk}"), count(DISTINCT "{kk}") FROM t'
        ).fetchone()
        regex = RE_DESYNPUF.pattern if key == "DESYNPUF_ID" else RE_CLM_ID.pattern
        # Scientific-notation plant signature: a float rendering of a big integer
        # id, e.g. "8.87e+14" / "1.23E15". Requires a decimal point + exponent so
        # we don't false-flag valid hex ids that merely contain an 'E'.
        bad_fmt, has_ws, has_lower, has_sci, lmin, lmax = con.sql(
            f'''SELECT
                  count(*) FILTER (WHERE "{kk}" IS NOT NULL AND NOT regexp_matches("{kk}", '{regex}')),
                  count(*) FILTER (WHERE "{kk}" <> trim("{kk}")),
                  count(*) FILTER (WHERE "{kk}" <> upper("{kk}")),
                  count(*) FILTER (WHERE regexp_matches("{kk}", '^[0-9]*\\.?[0-9]+[eE][+-]?[0-9]+$')),
                  min(length("{kk}")), max(length("{kk}"))
                FROM t'''
        ).fetchone()
        out[key] = {
            "total": total, "non_null": nonnull, "nulls": total - nonnull,
            "distinct": distinct, "is_unique": distinct == nonnull,
            "dup_count": nonnull - distinct,
            "bad_format": bad_fmt, "whitespace": has_ws, "lowercase": has_lower,
            "sci_notation": has_sci, "len_min": lmin, "len_max": lmax,
            "format_regex": regex,
        }
    con.unregister("t")
    return out


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def list_tabular(d: Path) -> list[Path]:
    if not d.exists():
        return []
    return sorted(p for p in d.rglob("*") if p.is_file() and p.suffix.lower() in TABULAR_EXTS)


def md_file_section(con, path: Path, root: Path) -> tuple[str, list[str]]:
    rel = path.relative_to(root)
    buf = io.StringIO()
    buf.write(f"\n### `{rel}`\n\n")

    raw = sniff_raw(path)
    buf.write(f"- **size**: {raw['size_bytes']:,} bytes\n")
    buf.write(f"- **encoding**: {raw['encoding']}  |  **BOM**: {raw['bom']}  |  "
              f"**newline**: {raw['newline']}  |  **delimiter**: {raw['delimiter']}\n")
    buf.write(f"- **header?**: {raw['has_header_guess']}\n")
    buf.write(f"- **line 1**: `{raw['first_line_preview']}`\n\n")

    try:
        prof = profile_columns(con, path)
        keys = profile_keys(con, path)
    except Exception as e:  # noqa: BLE001 — surface, never crash the whole run
        buf.write(f"- ⚠️ structured profiling failed: `{e}`\n")
        return buf.getvalue(), []

    buf.write(f"- **rows**: {prof['row_count']:,}  |  **columns**: {len(prof['columns'])}\n")

    if keys:
        buf.write("\n**Key-field diagnostics**\n\n")
        for k, s in keys.items():
            flags = []
            if not s["is_unique"]:
                flags.append(f"⚠️ {s['dup_count']:,} duplicate keys")
            if s["nulls"]:
                flags.append(f"⚠️ {s['nulls']:,} nulls")
            if s["bad_format"]:
                flags.append(f"⚠️ {s['bad_format']:,} fail format `{s['format_regex']}`")
            if s["whitespace"]:
                flags.append(f"⚠️ {s['whitespace']:,} have whitespace")
            if s["lowercase"]:
                flags.append(f"⚠️ {s['lowercase']:,} contain lowercase")
            if s["sci_notation"]:
                flags.append(f"⚠️ {s['sci_notation']:,} look like scientific notation")
            if s["len_min"] != s["len_max"]:
                flags.append(f"⚠️ length varies {s['len_min']}–{s['len_max']}")
            status = "; ".join(flags) if flags else "✅ clean (unique, well-formed, consistent length)"
            buf.write(f"- `{k}`: {s['distinct']:,} distinct of {s['total']:,} — {status}\n")

    buf.write("\n**Columns** (name · null% · ≈distinct · min/max). _≈distinct is "
              "HyperLogLog-approximate; key columns have exact counts above._\n\n")
    buf.write("| # | column | null% | ≈distinct | min | max |\n|--:|---|--:|--:|---|---|\n")
    for i, c in enumerate(prof["col_stats"], 1):
        mn = ("" if c["min"] is None else str(c["min"]))[:22]
        mx = ("" if c["max"] is None else str(c["max"]))[:22]
        buf.write(f"| {i} | `{c['name']}` | {c['null_pct']:.1f} | {c['distinct']:,} | {mn} | {mx} |\n")

    return buf.getvalue(), prof["columns"]


def main() -> int:
    con = duckdb.connect()
    old_files = list_tabular(RAW_OLD)
    new_files = list_tabular(RAW_NEW)

    buf = io.StringIO()
    buf.write("# Phase 0 — Data Profiling Notes\n\n")
    buf.write("_Generated by `python -m src.profile`. Discovers structure of both "
              "source systems; assumes nothing about the new system's schema._\n\n")
    buf.write(f"- OLD files found: **{len(old_files)}** under `data/raw/old/`\n")
    buf.write(f"- NEW files found: **{len(new_files)}** under `data/raw/new/`\n")
    if not new_files:
        buf.write("\n> ⚠️ **No new-system files found yet.** Place the extracted new-system "
                  "files under `data/raw/new/` (see README) and rerun.\n")

    schema_index: dict[str, list[str]] = {}

    buf.write("\n## OLD system (CMS DE-SynPUF, source of truth)\n")
    for p in old_files:
        section, cols = md_file_section(con, p, RAW_OLD)
        buf.write(section)
        schema_index[f"OLD::{p.name}"] = cols

    buf.write("\n## NEW system (under test)\n")
    for p in new_files:
        section, cols = md_file_section(con, p, RAW_NEW)
        buf.write(section)
        schema_index[f"NEW::{p.name}"] = cols

    # ---- schema diff: match new files to old by best column overlap ----
    if new_files and old_files:
        buf.write("\n## OLD ↔ NEW schema comparison\n\n")
        old_schemas = {k[5:]: set(v) for k, v in schema_index.items() if k.startswith("OLD::")}
        for nf in new_files:
            ncols = set(schema_index[f"NEW::{nf.name}"])
            # best-overlap old table
            best, best_ov = None, -1
            for oname, ocols in old_schemas.items():
                ov = len(ncols & ocols)
                if ov > best_ov:
                    best, best_ov = oname, ov
            ocols = old_schemas.get(best, set())
            buf.write(f"\n### NEW `{nf.name}`  ↔  OLD `{best}` (overlap {best_ov} cols)\n\n")
            missing = sorted(ocols - ncols)
            added = sorted(ncols - ocols)
            buf.write(f"- **in OLD but missing from NEW** ({len(missing)}): "
                      f"{', '.join(f'`{c}`' for c in missing) or '—'}\n")
            buf.write(f"- **in NEW but not in OLD** ({len(added)}): "
                      f"{', '.join(f'`{c}`' for c in added) or '—'}\n")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(buf.getvalue())
    print(f"Wrote {OUT}  ({len(old_files)} old + {len(new_files)} new files profiled)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
