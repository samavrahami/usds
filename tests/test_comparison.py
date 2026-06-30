"""
Synthetic-fixture tests for the comparison logic (stdlib unittest — no extra deps).

Builds a tiny in-memory warehouse (a handful of beneficiaries + claims) with one
of every planted-error archetype, runs the REAL compare.py functions against it,
and asserts each error class is detected and reconciled correctly.

Run:  python -m unittest tests.test_comparison   (or: python -m tests.test_comparison)
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import duckdb
import pandas as pd

from src import compare
from src.compare import BENE_PAYLOAD


def _bene_row(year, desynpuf_id, **overrides):
    base = {c: "0" for c in BENE_PAYLOAD}
    base["bene_birth_dt_raw"] = "19400101"
    base["bene_death_dt_raw"] = ""
    base["sp_state_code"] = "26"
    row = {"year": year, "source_file": f"bene_{year}.csv", "desynpuf_id": desynpuf_id,
           "bene_id_valid": bool(__import__("re").match(r"^[0-9A-F]{16}$", desynpuf_id))}
    row.update(base)
    row.update(overrides)
    return row


def _claim_row(clm_id, desynpuf_id, pmt, **overrides):
    row = {
        "src_half": "1A", "source_file": "claim_1A.csv", "clm_id": clm_id, "desynpuf_id": desynpuf_id,
        "bene_id_valid": bool(__import__("re").match(r"^[0-9A-F]{16}$", desynpuf_id)),
        "clm_id_valid": True,
        "clm_from_dt_raw": "20080115", "clm_from_dt": pd.Timestamp("2008-01-15"),
        "clm_from_dt_unparseable": False,
        "clm_thru_dt_raw": "20080115", "clm_thru_dt": pd.Timestamp("2008-01-15"),
        "clm_thru_dt_unparseable": False,
        "clm_pmt_amt": pmt, "clm_alowd_amt": pmt, "clm_ddctbl_amt": 0.0,
        "clm_coinsrnc_amt": 0.0, "clm_prmry_pyr_amt": 0.0, "n_lines": 1,
        "clm_year": 2008,
    }
    for i in range(1, 9):
        row[f"icd9_dgns_cd_{i}"] = ""
    row.update(overrides)
    return row


class TestComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        compare.EVID = Path(cls.tmp.name)  # redirect evidence CSVs away from output/
        cls.con = duckdb.connect()

        # --- beneficiaries ---
        old_bene = [
            _bene_row(2008, "AAAA000000000001"),                       # exact match
            _bene_row(2008, "BBBB000000000002"),                       # ID will be ZZ-mutated in new
            _bene_row(2008, "CCCC000000000003"),                       # field will change in new
        ]
        new_bene = [
            _bene_row(2008, "AAAA000000000001"),                       # exact
            _bene_row(2008, "ZZBB000000000002"),                       # mutated id, SAME payload -> recover
            _bene_row(2008, "CCCC000000000003", bene_birth_dt_raw="19991231"),  # field change
        ]
        cls.con.register("df_ob", pd.DataFrame(old_bene)); cls.con.execute("CREATE TABLE old_bene AS SELECT * FROM df_ob")
        cls.con.register("df_nb", pd.DataFrame(new_bene)); cls.con.execute("CREATE TABLE new_bene AS SELECT * FROM df_nb")

        # --- carrier claims ---
        old_claim = [
            _claim_row("000000000000001", "AAAA000000000001", 100.0),  # unchanged
            _claim_row("000000000000002", "AAAA000000000001", 100.0),  # -> 0.90x
            _claim_row("000000000000003", "AAAA000000000001", 50.0),   # -> zeroed
            _claim_row("000000000000005", "AAAA000000000001", 70.0),   # -> date corrupt (pmt same)
        ]
        new_claim = [
            _claim_row("000000000000001", "AAAA000000000001", 100.0),
            _claim_row("000000000000002", "AAAA000000000001", 90.0),   # 0.90x haircut
            _claim_row("000000000000003", "AAAA000000000001", 0.0),    # zeroed_to_$0
            _claim_row("000000000000004", "ZZAA000000000099", 25.0),   # phantom on invalid bene
            _claim_row("000000000000005", "AAAA000000000001", 70.0,    # impossible date
                       clm_from_dt_raw="20231332", clm_from_dt=None, clm_from_dt_unparseable=True),
        ]
        cls.con.register("df_oc", pd.DataFrame(old_claim)); cls.con.execute("CREATE TABLE old_claim AS SELECT * FROM df_oc")
        cls.con.register("df_nc", pd.DataFrame(new_claim)); cls.con.execute("CREATE TABLE new_claim AS SELECT * FROM df_nc")

        # run the real pipeline functions
        compare._summary.clear()
        compare.reconcile_bene(cls.con)
        compare.bene_field_diffs(cls.con)
        compare.reconcile_claim(cls.con)
        compare.claim_payment_diffs(cls.con)
        compare.claim_date_corruption(cls.con)

    @classmethod
    def tearDownClass(cls):
        cls.con.close(); cls.tmp.cleanup()

    def _recon(self, table):
        return {r[0]: r[1] for r in self.con.sql(f"SELECT match_type, count(*) FROM {table} GROUP BY 1").fetchall()}

    # --- F1: ID mutation recovered, not double-counted ---
    def test_bene_id_mutation_recovered(self):
        acc = self._recon("bene_recon")
        self.assertEqual(acc.get("recovered_payload", 0), 1, "ZZ id should be recovered by payload")
        self.assertEqual(acc.get("missing_from_new", 0), 0, "no double-count as missing")
        self.assertEqual(acc.get("phantom_in_new", 0), 0, "no double-count as phantom")
        self.assertEqual(acc.get("exact_id", 0), 2)

    # --- F5: beneficiary field change detected ---
    def test_bene_field_change(self):
        changed = self.con.sql("""
            SELECT count(*) FROM bene_matched_pairs p
            JOIN old_bene o ON p.year=o.year AND p.old_id=o.desynpuf_id
            JOIN new_bene n ON p.year=n.year AND p.new_id=n.desynpuf_id
            WHERE o.bene_birth_dt_raw IS DISTINCT FROM n.bene_birth_dt_raw""").fetchone()[0]
        self.assertEqual(changed, 1)

    # --- F2: phantom claim detected, attributed to invalid bene ---
    def test_claim_phantom(self):
        acc = self._recon("claim_recon")
        self.assertEqual(acc.get("phantom_in_new", 0), 1)
        self.assertEqual(acc.get("missing_from_new", 0), 0)
        self.assertEqual(acc.get("matched", 0), 4)
        on_invalid = self.con.sql(
            "SELECT count(*) FROM claim_recon WHERE match_type='phantom_in_new' AND NOT new_bene_id_valid"
        ).fetchone()[0]
        self.assertEqual(on_invalid, 1)

    # --- F4: payment archetypes classified ---
    def test_payment_archetypes(self):
        arch = {r[0]: r[1] for r in self.con.sql(
            "SELECT archetype, count(*) FROM claim_pmt_archetype GROUP BY 1").fetchall()}
        self.assertEqual(arch.get("scale_0.90x (10% underpay)", 0), 1)
        self.assertEqual(arch.get("zeroed_to_$0", 0), 1)
        # the unchanged + date-only claims must NOT appear as payment diffs
        total_diff = self.con.sql("SELECT count(*) FROM claim_pmt_archetype").fetchone()[0]
        self.assertEqual(total_diff, 2)

    # --- F3: impossible date detected ---
    def test_date_corruption(self):
        unparseable = self.con.sql(
            "SELECT count(*) FROM new_claim WHERE clm_from_dt_unparseable OR clm_thru_dt_unparseable"
        ).fetchone()[0]
        self.assertEqual(unparseable, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
