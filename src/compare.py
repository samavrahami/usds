"""
compare.py — Phase 2/3. Discrepancy detection + reconciliation + trends.

Runs a sequence of *named checks* against data/warehouse.duckdb. Each check:
  * persists a result table in the warehouse (for report.py),
  * writes an evidence CSV to output/discrepancies/,
  * contributes a row to output/discrepancies/_summary.csv (the scorecard backbone).

Comparison rules:
  * Beneficiaries matched on (year, DESYNPUF_ID); the ZZ-mutated ids are reconciled
    back to their originals by a full non-id PAYLOAD fingerprint (verified 1:1), so a
    single mutated record is not double-counted as both dropped and fabricated.
  * Carrier claims matched on CLM_ID.
  * Money compared with exact DECIMAL equality (no float tolerance needed — values
    are 2-dp; a documented $0.00 tolerance).

Usage:
    python -m src.compare
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
WAREHOUSE = ROOT / "data" / "warehouse.duckdb"
EVID = ROOT / "output" / "discrepancies"

# beneficiary value columns (lowercased warehouse names). Dates compared as RAW
# strings to surface reformatting; the rest as their typed values.
BENE_PAYLOAD = (
    ["bene_birth_dt_raw", "bene_death_dt_raw",
     "bene_sex_ident_cd", "bene_race_cd", "bene_esrd_ind",
     "sp_state_code", "bene_county_cd",
     "sp_alzhdmta", "sp_chf", "sp_chrnkidn", "sp_cncr", "sp_copd", "sp_depressn",
     "sp_diabetes", "sp_ischmcht", "sp_osteoprs", "sp_ra_oa", "sp_strketia",
     "bene_hi_cvrage_tot_mons", "bene_smi_cvrage_tot_mons",
     "bene_hmo_cvrage_tot_mons", "plan_cvrg_mos_num",
     "medreimb_ip", "benres_ip", "pppymt_ip",
     "medreimb_op", "benres_op", "pppymt_op",
     "medreimb_car", "benres_car", "pppymt_car"]
)
CLAIM_MONEY = ["clm_pmt_amt", "clm_alowd_amt", "clm_ddctbl_amt",
               "clm_coinsrnc_amt", "clm_prmry_pyr_amt"]
CLAIM_FIELDS = ["clm_from_dt_raw", "clm_thru_dt_raw", "n_lines",
                *(f"icd9_dgns_cd_{i}" for i in range(1, 9)), *CLAIM_MONEY]

_summary: list[dict] = []


def record(check: str, level: str, count, dollars=None, note: str = "") -> None:
    _summary.append({"check": check, "level": level, "count": count,
                     "dollar_impact": dollars if dollars is not None else "",
                     "note": note})
    d = f" | ${dollars:,.2f}" if isinstance(dollars, (int, float)) else ""
    print(f"  [{check}] {count:,}{d}  {note}")


def export(con, name: str, sql: str) -> int:
    """Run sql, save full result to CSV, return row count."""
    rel = con.sql(sql)
    df = rel.df()
    EVID.mkdir(parents=True, exist_ok=True)
    df.to_csv(EVID / f"{name}.csv", index=False)
    return len(df)


def _payload_eq(a: str, b: str, cols: list[str]) -> str:
    return " AND ".join(f'{a}."{c}" IS NOT DISTINCT FROM {b}."{c}"' for c in cols)


# --------------------------------------------------------------------------- #
# A. Beneficiary structural reconciliation (with ZZ payload recovery)
# --------------------------------------------------------------------------- #
def reconcile_bene(con) -> None:
    print("Beneficiary reconciliation:")
    payload_eq = _payload_eq("o", "n", BENE_PAYLOAD)
    con.execute("DROP TABLE IF EXISTS bene_recon")
    con.execute(f"""
    CREATE TABLE bene_recon AS
    WITH exact AS (
        SELECT o.year, o.desynpuf_id AS old_id, n.desynpuf_id AS new_id, 'exact_id' AS match_type
        FROM old_bene o JOIN new_bene n
          ON o.year = n.year AND o.desynpuf_id = n.desynpuf_id
    ),
    old_un AS (
        SELECT o.* FROM old_bene o
        LEFT JOIN exact e ON o.year=e.year AND o.desynpuf_id=e.old_id
        WHERE e.old_id IS NULL
    ),
    new_un AS (
        SELECT n.* FROM new_bene n
        LEFT JOIN exact e ON n.year=e.year AND n.desynpuf_id=e.new_id
        WHERE e.new_id IS NULL
    ),
    recovered AS (
        SELECT o.year, o.desynpuf_id AS old_id, n.desynpuf_id AS new_id,
               'recovered_payload' AS match_type
        FROM old_un o JOIN new_un n
          ON o.year = n.year AND {payload_eq}
    )
    SELECT * FROM exact
    UNION ALL SELECT * FROM recovered
    UNION ALL  -- still-missing old records (no payload twin in new)
      SELECT o.year, o.desynpuf_id AS old_id, NULL AS new_id, 'missing_from_new' AS match_type
      FROM old_un o
      WHERE NOT EXISTS (SELECT 1 FROM new_un n WHERE n.year=o.year AND {payload_eq})
    UNION ALL  -- truly fabricated new records (no payload twin in old)
      SELECT n.year, NULL AS old_id, n.desynpuf_id AS new_id, 'phantom_in_new' AS match_type
      FROM new_un n
      WHERE NOT EXISTS (SELECT 1 FROM old_bene o WHERE o.year=n.year AND {payload_eq})
    """)
    acc = {r[0]: r[1] for r in con.sql(
        "SELECT match_type, count(*) FROM bene_recon GROUP BY 1").fetchall()}
    for mt in ("exact_id", "recovered_payload", "missing_from_new", "phantom_in_new"):
        record(f"bene_{mt}", "A.structural", acc.get(mt, 0))
    # evidence: the recovered id-mutation pairs + any true missing/phantom
    export(con, "bene_id_mutation_recovered",
           "SELECT year, old_id, new_id FROM bene_recon WHERE match_type='recovered_payload' ORDER BY year, old_id")
    export(con, "bene_missing_or_phantom",
           "SELECT * FROM bene_recon WHERE match_type IN ('missing_from_new','phantom_in_new') ORDER BY match_type, year")
    # reconciliation accounting must tie out to old/new totals
    old_n = con.sql("SELECT count(*) FROM old_bene").fetchone()[0]
    new_n = con.sql("SELECT count(*) FROM new_bene").fetchone()[0]
    accounted_old = acc.get("exact_id", 0) + acc.get("recovered_payload", 0) + acc.get("missing_from_new", 0)
    accounted_new = acc.get("exact_id", 0) + acc.get("recovered_payload", 0) + acc.get("phantom_in_new", 0)
    print(f"    accounting: old {accounted_old:,}/{old_n:,}  new {accounted_new:,}/{new_n:,} "
          f"{'OK' if accounted_old==old_n and accounted_new==new_n else 'MISMATCH'}")


# --------------------------------------------------------------------------- #
# B. Beneficiary field-level mismatches (matched records only)
# --------------------------------------------------------------------------- #
def bene_field_diffs(con) -> None:
    print("Beneficiary field-level diffs (matched records):")
    # join matched pairs back to the value rows
    con.execute("DROP TABLE IF EXISTS bene_matched_pairs")
    con.execute("""
    CREATE TABLE bene_matched_pairs AS
    SELECT r.year, r.old_id, r.new_id, r.match_type
    FROM bene_recon r WHERE r.match_type IN ('exact_id','recovered_payload')
    """)
    # per-column mismatch counts
    scorecard = []
    rows = con.sql("SELECT count(*) FROM bene_matched_pairs").fetchone()[0]
    for c in BENE_PAYLOAD:
        d = con.sql(f"""
            SELECT count(*) FROM bene_matched_pairs p
            JOIN old_bene o ON p.year=o.year AND p.old_id=o.desynpuf_id
            JOIN new_bene n ON p.year=n.year AND p.new_id=n.desynpuf_id
            WHERE o."{c}" IS DISTINCT FROM n."{c}"
        """).fetchone()[0]
        if d:
            scorecard.append({"column": c, "mismatches": d, "match_rate_pct": round(100*(rows-d)/rows, 4)})
    scorecard.sort(key=lambda x: -x["mismatches"])
    EVID.mkdir(parents=True, exist_ok=True)
    with open(EVID / "bene_field_scorecard.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["column", "mismatches", "match_rate_pct"])
        w.writeheader(); w.writerows(scorecard)
    con.execute("DROP TABLE IF EXISTS bene_field_scorecard")
    con.execute("CREATE TABLE bene_field_scorecard AS SELECT * FROM read_csv_auto('"
                + str(EVID / "bene_field_scorecard.csv").replace("'", "''") + "')") if scorecard else None

    # beneficiaries with >=1 changed field
    any_diff = " OR ".join(f'o."{c}" IS DISTINCT FROM n."{c}"' for c in BENE_PAYLOAD)
    n_changed = con.sql(f"""
        SELECT count(*) FROM bene_matched_pairs p
        JOIN old_bene o ON p.year=o.year AND p.old_id=o.desynpuf_id
        JOIN new_bene n ON p.year=n.year AND p.new_id=n.desynpuf_id
        WHERE {any_diff}
    """).fetchone()[0]
    record("bene_field_mismatch_records", "B.field", n_changed,
           note=f"matched beneficiaries with >=1 changed field; top: "
                f"{', '.join(s['column'] for s in scorecard[:3])}")
    # evidence sample: long format (year, old_id, column, old_val, new_val)
    union_parts = "\nUNION ALL\n".join(
        f"""SELECT n.source_file, p.year, p.old_id, p.new_id, '{c}' AS col_name,
                   o."{c}"::VARCHAR AS old_val, n."{c}"::VARCHAR AS new_val
            FROM bene_matched_pairs p
            JOIN old_bene o ON p.year=o.year AND p.old_id=o.desynpuf_id
            JOIN new_bene n ON p.year=n.year AND p.new_id=n.desynpuf_id
            WHERE o."{c}" IS DISTINCT FROM n."{c}\""""
        for c in [s["column"] for s in scorecard]
    )
    if union_parts:
        export(con, "bene_field_mismatches", f"SELECT * FROM ({union_parts}) ORDER BY old_id, col_name")


# --------------------------------------------------------------------------- #
# A/B. Carrier claim reconciliation + payment/field mismatches
# --------------------------------------------------------------------------- #
def reconcile_claim(con) -> None:
    print("Carrier claim reconciliation:")
    con.execute("DROP TABLE IF EXISTS claim_recon")
    con.execute("""
    CREATE TABLE claim_recon AS
    SELECT COALESCE(o.clm_id, n.clm_id) AS clm_id,
           CASE WHEN o.clm_id IS NULL THEN 'phantom_in_new'
                WHEN n.clm_id IS NULL THEN 'missing_from_new'
                ELSE 'matched' END AS match_type,
           n.desynpuf_id AS new_bene_id, n.bene_id_valid AS new_bene_id_valid
    FROM old_claim o FULL OUTER JOIN new_claim n USING (clm_id)
    """)
    acc = {r[0]: r[1] for r in con.sql("SELECT match_type, count(*) FROM claim_recon GROUP BY 1").fetchall()}
    for mt in ("matched", "missing_from_new", "phantom_in_new"):
        record(f"claim_{mt}", "A.structural", acc.get(mt, 0))
    # duplicate CLM_IDs in either system
    for sys, tbl in (("old", "old_claim"), ("new", "new_claim")):
        dups = con.sql(f"SELECT count(*) FROM (SELECT clm_id FROM {tbl} GROUP BY 1 HAVING count(*)>1)").fetchone()[0]
        record(f"claim_dup_keys_{sys}", "A.structural", dups)
    # phantom claims: how many ride on ZZ (invalid) beneficiary ids
    zz = con.sql("SELECT count(*) FROM claim_recon WHERE match_type='phantom_in_new' AND NOT new_bene_id_valid").fetchone()[0]
    record("claim_phantom_on_invalid_bene", "A.structural", zz,
           note="fabricated claims attached to ZZ/invalid DESYNPUF_ID")
    export(con, "claim_phantom_sample",
           """SELECT n.* FROM new_claim n JOIN claim_recon r USING(clm_id)
              WHERE r.match_type='phantom_in_new' ORDER BY n.clm_id LIMIT 1000""")


def claim_payment_diffs(con) -> None:
    print("Carrier claim payment / field diffs (matched claims):")
    # one comparison table joining matched claims old vs new
    con.execute("DROP TABLE IF EXISTS claim_cmp")
    sel_o = ", ".join(f'o."{c}" AS o_{c}' for c in CLAIM_FIELDS)
    sel_n = ", ".join(f'n."{c}" AS n_{c}' for c in CLAIM_FIELDS)
    con.execute(f"""
    CREATE TABLE claim_cmp AS
    SELECT o.clm_id, o.desynpuf_id, o.clm_year, n.source_file,
           {sel_o}, {sel_n},
           (n.clm_pmt_amt - o.clm_pmt_amt) AS pmt_delta
    FROM old_claim o JOIN new_claim n USING (clm_id)
    """)
    # headline: claims whose claim payment differs
    pay = con.sql("""
        SELECT count(*) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt) AS n_diff,
               SUM(pmt_delta) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt) AS net_delta,
               SUM(abs(pmt_delta)) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt) AS abs_delta,
               count(*) FILTER (WHERE pmt_delta > 0) AS n_over,
               count(*) FILTER (WHERE pmt_delta < 0) AS n_under
        FROM claim_cmp
    """).fetchone()
    record("claim_payment_mismatch", "B.field", pay[0], float(pay[1] or 0),
           note=f"net delta (new-old); abs ${float(pay[2] or 0):,.2f}; "
                f"{pay[3]:,} over / {pay[4]:,} under")
    # per-money-field mismatch scorecard
    money_score = []
    for c in CLAIM_MONEY:
        d = con.sql(f"SELECT count(*) FROM claim_cmp WHERE o_{c} IS DISTINCT FROM n_{c}").fetchone()[0]
        money_score.append({"field": c, "mismatches": d})
    with open(EVID / "claim_money_field_scorecard.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["field", "mismatches"]); w.writeheader(); w.writerows(money_score)

    # archetype detection on differing claim payments (ratio + offset)
    con.execute("DROP TABLE IF EXISTS claim_pmt_archetype")
    con.execute("""
    CREATE TABLE claim_pmt_archetype AS
    SELECT *,
        CASE
          WHEN o_clm_pmt_amt = 0 AND n_clm_pmt_amt <> 0 THEN 'phantom_pay_on_$0_claim'
          WHEN n_clm_pmt_amt = 0 AND o_clm_pmt_amt <> 0 THEN 'zeroed_to_$0'
          WHEN round(n_clm_pmt_amt / o_clm_pmt_amt, 4) = 0.9000 THEN 'scale_0.90x (10% underpay)'
          WHEN round(n_clm_pmt_amt / o_clm_pmt_amt, 4) = 1.1000 THEN 'scale_1.10x (10% overpay)'
          WHEN pmt_delta = 5.00 THEN 'fixed_+$5'
          WHEN pmt_delta = -5.00 THEN 'fixed_-$5'
          ELSE 'other'
        END AS archetype
    FROM claim_cmp
    WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt
    """)
    export(con, "claim_payment_archetypes",
           """SELECT archetype, count(*) AS claims, round(sum(pmt_delta),2) AS net_delta,
                     round(avg(pmt_delta),2) AS avg_delta, round(min(pmt_delta),2) AS min_delta,
                     round(max(pmt_delta),2) AS max_delta
              FROM claim_pmt_archetype GROUP BY 1 ORDER BY claims DESC""")
    export(con, "claim_payment_mismatch_sample",
           """SELECT source_file, clm_id, desynpuf_id, clm_year, o_clm_pmt_amt, n_clm_pmt_amt, pmt_delta,
                     round(n_clm_pmt_amt/NULLIF(o_clm_pmt_amt,0),4) AS ratio, archetype
              FROM claim_pmt_archetype ORDER BY abs(pmt_delta) DESC LIMIT 1000""")

    # trend: payment mismatch by claim year. Year is taken from the OLD (trusted)
    # from-date so the 465 corrupted new dates don't pollute the buckets. Includes
    # total_claims + pct_mispaid so the rate (flat ~0.31%) is self-evident.
    export(con, "claim_payment_by_year",
           """SELECT o_clm_from_dt_raw[1:4] AS yyyy,
                     count(*) AS total_claims,
                     count(*) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt) AS n_diff,
                     round(sum(pmt_delta) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt),2) AS net_delta,
                     round(100.0 * count(*) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt)
                           / count(*), 3) AS pct_mispaid
              FROM claim_cmp GROUP BY 1 ORDER BY 1""")

    # trend: payment mismatch by beneficiary state (join to OLD beneficiary).
    # Includes total_claims + pct_mispaid so raw counts (which track state size) can
    # be normalised to a rate — the rate is flat (~0.31%), i.e. NOT state-targeted.
    export(con, "claim_payment_by_state",
           """SELECT b.sp_state_code AS state,
                     count(*) AS total_claims,
                     count(*) FILTER (WHERE c.o_clm_pmt_amt IS DISTINCT FROM c.n_clm_pmt_amt) AS n_diff,
                     round(sum(c.pmt_delta) FILTER (WHERE c.o_clm_pmt_amt IS DISTINCT FROM c.n_clm_pmt_amt),2) AS net_delta,
                     round(100.0 * count(*) FILTER (WHERE c.o_clm_pmt_amt IS DISTINCT FROM c.n_clm_pmt_amt)
                           / count(*), 3) AS pct_mispaid
              FROM claim_cmp c
              LEFT JOIN old_bene b ON c.desynpuf_id=b.desynpuf_id AND c.clm_year=b.year
              GROUP BY 1 HAVING n_diff>0 ORDER BY n_diff DESC""")


def claim_date_corruption(con) -> None:
    print("Carrier date corruption:")
    # invalid (unparseable) and out-of-range (outside 2008-2010) dates in NEW
    res = con.sql("""
        SELECT
          count(*) FILTER (WHERE clm_from_dt_unparseable OR clm_thru_dt_unparseable) AS unparseable,
          count(*) FILTER (WHERE clm_from_dt IS NOT NULL AND (year(clm_from_dt) < 2008 OR year(clm_from_dt) > 2010)) AS from_out_of_range,
          count(*) FILTER (WHERE clm_from_dt IS NOT NULL AND clm_thru_dt IS NOT NULL AND clm_thru_dt < clm_from_dt) AS thru_before_from
        FROM new_claim
    """).fetchone()
    record("claim_date_unparseable", "B.field", res[0], note="impossible dates e.g. month=13/day=32")
    record("claim_date_out_of_range", "B.field", res[1], note="parsed year outside 2008-2010")
    record("claim_date_thru_before_from", "B.field", res[2], note="thru date precedes from date")
    export(con, "claim_date_corruption_sample",
           """SELECT source_file, clm_id, desynpuf_id, clm_from_dt_raw, clm_thru_dt_raw
              FROM new_claim
              WHERE clm_from_dt_unparseable OR clm_thru_dt_unparseable
                 OR (clm_from_dt IS NOT NULL AND (year(clm_from_dt)<2008 OR year(clm_from_dt)>2010))
                 OR (clm_from_dt IS NOT NULL AND clm_thru_dt IS NOT NULL AND clm_thru_dt<clm_from_dt)
              ORDER BY clm_id LIMIT 1000""")


def discrepancies_by_source_file(con) -> None:
    """Rollup of every discrepancy class by the NEW-system file it was found in.
    Lets us test whether corruption concentrates in one file (it does not — it is
    content-based, evenly spread across 1A/1B and the three beneficiary years)."""
    print("Discrepancies by source file:")
    any_bene_diff = " OR ".join(f'o."{c}" IS DISTINCT FROM n."{c}"' for c in BENE_PAYLOAD)
    con.execute("DROP TABLE IF EXISTS discrepancies_by_source_file")
    con.execute(f"""
    CREATE TABLE discrepancies_by_source_file AS
      SELECT source_file, 'claim_payment_mismatch' AS discrepancy_type, count(*) AS n
        FROM claim_cmp WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt GROUP BY 1
      UNION ALL
      SELECT n.source_file, 'claim_phantom', count(*)
        FROM new_claim n JOIN claim_recon r USING(clm_id)
        WHERE r.match_type='phantom_in_new' GROUP BY 1
      UNION ALL
      SELECT source_file, 'claim_date_corruption', count(*)
        FROM new_claim WHERE clm_from_dt_unparseable OR clm_thru_dt_unparseable GROUP BY 1
      UNION ALL
      SELECT n.source_file, 'bene_id_mutation', count(*)
        FROM bene_recon r JOIN new_bene n ON r.year=n.year AND r.new_id=n.desynpuf_id
        WHERE r.match_type='recovered_payload' GROUP BY 1
      UNION ALL
      SELECT n.source_file, 'bene_field_mismatch', count(*)
        FROM bene_matched_pairs p
        JOIN old_bene o ON p.year=o.year AND p.old_id=o.desynpuf_id
        JOIN new_bene n ON p.year=n.year AND p.new_id=n.desynpuf_id
        WHERE {any_bene_diff} GROUP BY 1
    """)
    export(con, "discrepancies_by_source_file",
           "SELECT source_file, discrepancy_type, n AS count FROM discrepancies_by_source_file "
           "ORDER BY source_file, discrepancy_type")
    for r in con.sql("SELECT source_file, sum(n) FROM discrepancies_by_source_file GROUP BY 1 ORDER BY 1").fetchall():
        print(f"  {r[0]}: {r[1]:,} discrepancy rows")


def write_summary(con) -> None:
    EVID.mkdir(parents=True, exist_ok=True)
    with open(EVID / "_summary.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["check", "level", "count", "dollar_impact", "note"])
        w.writeheader(); w.writerows(_summary)
    (EVID / "_summary.json").write_text(json.dumps(_summary, indent=2, default=str))
    print(f"\nWrote {len(_summary)} checks to {EVID/'_summary.csv'}")


def main() -> int:
    con = duckdb.connect(str(WAREHOUSE))
    con.execute("PRAGMA threads=8")
    reconcile_bene(con)
    bene_field_diffs(con)
    reconcile_claim(con)
    claim_payment_diffs(con)
    claim_date_corruption(con)
    discrepancies_by_source_file(con)
    write_summary(con)
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
