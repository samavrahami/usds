"""
etl.py — Phase 1. Ingest + clean + load both systems into data/warehouse.duckdb.

Design principles (cleaning decisions ARE analysis decisions here):
  * Non-destructive: raw values are preserved alongside cleaned/typed ones
    (`*_raw` strings kept where a transform is applied: ids, dates).
  * Never silently coerce: unparseable dates / money are flagged + counted, not dropped.
  * Money as DECIMAL(12,2), never float, so we don't manufacture penny discrepancies.
  * Carrier files have no claim-level payment column, so claim money is the row-wise
    sum of the 13 line columns (see schema.sum_money_expr).

Tables built:
  old_bene / new_bene     — beneficiary summary, 3 years unioned, typed
  old_claim / new_claim   — carrier claims at CLAIM grain, typed + money aggregates

Usage:
    python -m src.etl
"""
from __future__ import annotations

import time
from pathlib import Path

import duckdb

from . import schema as S

ROOT = Path(__file__).resolve().parents[1]
WAREHOUSE = ROOT / "data" / "warehouse.duckdb"


def _csv(con, path: str):
    """read_csv_auto with all_varchar so we control every cast explicitly."""
    p = str(ROOT / path).replace("'", "''")
    return f"read_csv_auto('{p}', all_varchar=true)"


# --------------------------------------------------------------------------- #
# Beneficiary
# --------------------------------------------------------------------------- #
def build_bene(con, table: str, files: dict[int, str]) -> None:
    # discover full column list from the first file's header
    first = next(iter(files.values()))
    cols = con.sql(f"SELECT * FROM {_csv(con, first)} LIMIT 0").columns

    # typed projection, year-by-year, unioned
    selects = []
    for year, path in files.items():
        proj = [f"{year} AS year", f"'{Path(path).name}' AS source_file",
                f'"{S.BENE_KEY}" AS desynpuf_id',
                f"regexp_matches(\"{S.BENE_KEY}\", '{S.RE_DESYNPUF}') AS bene_id_valid"]
        for d in S.BENE_DATE_COLS:
            proj.append(f'"{d}" AS {d.lower()}_raw')
            proj.append(f"{S.parse_date_expr(d)} AS {d.lower()}")
        for c in S.BENE_DEMO_COLS + S.BENE_CHRONIC_COLS:
            proj.append(f'"{c}" AS {c.lower()}')
        for c in S.BENE_COVERAGE_COLS:
            proj.append(f'TRY_CAST("{c}" AS INTEGER) AS {c.lower()}')
        for c in S.BENE_MONEY_COLS:
            proj.append(f'TRY_CAST("{c}" AS DECIMAL(12,2)) AS {c.lower()}')
        selects.append(f"SELECT {', '.join(proj)} FROM {_csv(con, path)}")

    con.execute(f"DROP TABLE IF EXISTS {table}")
    con.execute(f"CREATE TABLE {table} AS\n" + "\nUNION ALL\n".join(selects))
    n = con.sql(f"SELECT count(*) FROM {table}").fetchone()[0]
    print(f"  {table}: {n:,} rows ({len(cols)} source cols)")


# --------------------------------------------------------------------------- #
# Carrier claims (claim grain)
# --------------------------------------------------------------------------- #
def build_claim(con, table: str, files: list[str]) -> None:
    selects = []
    for path in files:
        half = "1A" if "1A" in path else "1B"
        proj = [
            f"'{half}' AS src_half",
            f"'{Path(path).name}' AS source_file",
            f'"{S.CLAIM_KEY}" AS clm_id',
            f'"{S.CARRIER_BENE_KEY}" AS desynpuf_id',
            f"regexp_matches(\"{S.CARRIER_BENE_KEY}\", '{S.RE_DESYNPUF}') AS bene_id_valid",
            f"regexp_matches(\"{S.CLAIM_KEY}\", '{S.RE_CLM_ID}') AS clm_id_valid",
        ]
        for d in S.CLAIM_DATE_COLS:
            lc = d.lower()
            proj.append(f'"{d}" AS {lc}_raw')
            proj.append(f"{S.parse_date_expr(d)} AS {lc}")
            proj.append(f"({S.parse_date_expr(d)} IS NULL AND NULLIF(\"{d}\",'') IS NOT NULL) AS {lc}_unparseable")
        # claim-level money aggregates from the 13 line columns
        for out, prefix in S.LINE_MONEY_GROUPS.items():
            proj.append(f"{S.sum_money_expr(prefix)} AS {out}")
        proj.append(f"{S.count_lines_expr()} AS n_lines")
        # claim-level diagnosis codes (kept raw for code-set comparison)
        for dx in S.CLAIM_DX_COLS:
            proj.append(f'"{dx}" AS {dx.lower()}')
        selects.append(f"SELECT {', '.join(proj)} FROM {_csv(con, path)}")

    con.execute(f"DROP TABLE IF EXISTS {table}")
    con.execute(f"CREATE TABLE {table} AS\n" + "\nUNION ALL\n".join(selects))
    n = con.sql(f"SELECT count(*) FROM {table}").fetchone()[0]
    # add a derived claim year (from parsed from-date) for trend slicing
    con.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS clm_year INTEGER")
    con.execute(f"UPDATE {table} SET clm_year = year(clm_from_dt)")
    print(f"  {table}: {n:,} rows")


def main() -> int:
    t0 = time.time()
    WAREHOUSE.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(WAREHOUSE))
    con.execute("PRAGMA threads=8")

    print("Beneficiary:")
    build_bene(con, "old_bene", S.OLD_BENE)
    build_bene(con, "new_bene", S.NEW_BENE)

    print("Carrier claims (claim grain):")
    build_claim(con, "old_claim", S.OLD_CARRIER)
    build_claim(con, "new_claim", S.NEW_CARRIER)

    # quick parse-quality accounting, surfaced immediately
    print("\nParse-quality (new system):")
    bad_dates = con.sql(
        "SELECT count(*) FROM new_claim WHERE clm_from_dt_unparseable OR clm_thru_dt_unparseable"
    ).fetchone()[0]
    bad_ids = con.sql("SELECT count(*) FROM new_claim WHERE NOT bene_id_valid").fetchone()[0]
    print(f"  claims with unparseable from/thru date : {bad_dates:,}")
    print(f"  claims with non-conforming DESYNPUF_ID : {bad_ids:,}")

    con.close()
    print(f"\nBuilt {WAREHOUSE} in {time.time()-t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
