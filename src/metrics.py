"""
metrics.py — Phase 3. Roll the discrepancy checks up into headline metrics and
an overall accuracy assessment, written to output/metrics.json for report.py.

Key question it answers: "If we cut over to the new system today, what fraction of
claims would pay incorrectly, and how many dollars would be misdirected?"

Dollars-at-risk on cutover =
    gross |payment delta| on matched-but-mistated claims   (mis-paid)
  + total new payment on phantom (fabricated) claims        (paid but shouldn't exist)
  + total old payment on dropped claims                     (owed but would not be paid; =0 here)

Usage:
    python -m src.metrics
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb

from .compare import BENE_PAYLOAD

ROOT = Path(__file__).resolve().parents[1]
WAREHOUSE = ROOT / "data" / "warehouse.duckdb"
OUT = ROOT / "output" / "metrics.json"


def main() -> int:
    con = duckdb.connect(str(WAREHOUSE))
    one = lambda q: con.sql(q).fetchone()

    m: dict = {}

    # ---- beneficiary ----
    b_total = one("SELECT count(*) FROM old_bene")[0]
    b_acc = {r[0]: r[1] for r in con.sql("SELECT match_type, count(*) FROM bene_recon GROUP BY 1").fetchall()}
    # beneficiaries (matched on key) with >=1 changed value field
    any_diff = " OR ".join(f'o."{c}" IS DISTINCT FROM n."{c}"' for c in BENE_PAYLOAD)
    b_changed = one(f"""
        SELECT count(*) FROM bene_matched_pairs p
        JOIN old_bene o ON p.year=o.year AND p.old_id=o.desynpuf_id
        JOIN new_bene n ON p.year=n.year AND p.new_id=n.desynpuf_id
        WHERE {any_diff}""")[0]
    m["beneficiary"] = {
        "total": b_total,
        "exact_id": b_acc.get("exact_id", 0),
        "id_mutated_recovered": b_acc.get("recovered_payload", 0),
        "missing_from_new": b_acc.get("missing_from_new", 0),
        "phantom_in_new": b_acc.get("phantom_in_new", 0),
        "field_mismatch_records": b_changed,
        # match rate = records identical in key AND all compared fields
        "fully_matching": b_acc.get("exact_id", 0) + b_acc.get("recovered_payload", 0) - (b_changed or 0),
    }
    m["beneficiary"]["accuracy_pct"] = round(100 * m["beneficiary"]["fully_matching"] / b_total, 4)

    # ---- carrier claims ----
    c_acc = {r[0]: r[1] for r in con.sql("SELECT match_type, count(*) FROM claim_recon GROUP BY 1").fetchall()}
    c_old = one("SELECT count(*) FROM old_claim")[0]
    c_new = one("SELECT count(*) FROM new_claim")[0]
    pay = one("""
        SELECT count(*) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt),
               SUM(pmt_delta) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt),
               SUM(abs(pmt_delta)) FILTER (WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt)
        FROM claim_cmp""")
    phantom_pay = one("""
        SELECT COALESCE(SUM(n.clm_pmt_amt),0) FROM new_claim n
        JOIN claim_recon r USING(clm_id) WHERE r.match_type='phantom_in_new'""")[0]
    dropped_pay = one("""
        SELECT COALESCE(SUM(o.clm_pmt_amt),0) FROM old_claim o
        JOIN claim_recon r USING(clm_id) WHERE r.match_type='missing_from_new'""")[0]
    # any field (not just payment) mismatched on matched claims
    any_field = one("""
        SELECT count(*) FROM claim_cmp
        WHERE o_clm_pmt_amt IS DISTINCT FROM n_clm_pmt_amt
           OR o_clm_alowd_amt IS DISTINCT FROM n_clm_alowd_amt
           OR o_clm_ddctbl_amt IS DISTINCT FROM n_clm_ddctbl_amt
           OR o_clm_coinsrnc_amt IS DISTINCT FROM n_clm_coinsrnc_amt
           OR o_clm_prmry_pyr_amt IS DISTINCT FROM n_clm_prmry_pyr_amt
           OR o_clm_from_dt_raw IS DISTINCT FROM n_clm_from_dt_raw
           OR o_clm_thru_dt_raw IS DISTINCT FROM n_clm_thru_dt_raw""")[0]

    pay_mismatch = pay[0]
    net_delta = float(pay[1] or 0)
    abs_delta = float(pay[2] or 0)
    dollars_at_risk = abs_delta + float(phantom_pay) + float(dropped_pay)
    incorrect_claims = pay_mismatch + c_acc.get("phantom_in_new", 0)  # mispaid + shouldn't-exist
    m["carrier"] = {
        "old_total": c_old, "new_total": c_new,
        "matched": c_acc.get("matched", 0),
        "missing_from_new": c_acc.get("missing_from_new", 0),
        "phantom_in_new": c_acc.get("phantom_in_new", 0),
        "payment_mismatch_claims": pay_mismatch,
        "any_field_mismatch_claims": any_field,
        "payment_net_delta": round(net_delta, 2),
        "payment_abs_delta": round(abs_delta, 2),
        "phantom_payment_total": round(float(phantom_pay), 2),
        "dropped_payment_total": round(float(dropped_pay), 2),
        "payment_match_rate_pct": round(100 * (c_acc.get("matched", 0) - pay_mismatch) / c_acc.get("matched", 1), 4),
    }

    # ---- headline cutover accuracy assessment ----
    total_new_claims = c_new
    m["cutover"] = {
        "claims_paying_incorrectly": incorrect_claims,
        "pct_claims_paying_incorrectly": round(100 * incorrect_claims / total_new_claims, 4),
        "dollars_misdirected": round(dollars_at_risk, 2),
        "breakdown": {
            "mispaid_matched_claims_abs": round(abs_delta, 2),
            "phantom_claim_payments": round(float(phantom_pay), 2),
            "dropped_claim_payments": round(float(dropped_pay), 2),
        },
    }

    OUT.write_text(json.dumps(m, indent=2))
    print(json.dumps(m, indent=2))
    print(f"\nWrote {OUT}")
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
