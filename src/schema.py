"""
schema.py — shared column definitions for the DE-SynPUF carrier + beneficiary
files, plus small SQL-fragment helpers. Centralised so etl.py and compare.py
agree on grain and on how claim-level money is derived from the 13 line columns.
"""
from __future__ import annotations

# --- file locations (relative to repo root) ---
OLD_BENE = {
    2008: "data/raw/old/DE1_0_2008_Beneficiary_Summary_File_Sample_1.csv",
    2009: "data/raw/old/DE1_0_2009_Beneficiary_Summary_File_Sample_1.csv",
    2010: "data/raw/old/DE1_0_2010_Beneficiary_Summary_File_Sample_1.csv",
}
NEW_BENE = {
    2008: "data/raw/new/DE1_0_2008_Beneficiary_Summary_File_Sample_1_NEWSYSTEM.csv",
    2009: "data/raw/new/DE1_0_2009_Beneficiary_Summary_File_Sample_1_NEWSYSTEM.csv",
    2010: "data/raw/new/DE1_0_2010_Beneficiary_Summary_File_Sample_1_NEWSYSTEM.csv",
}
OLD_CARRIER = [
    "data/raw/old/DE1_0_2008_to_2010_Carrier_Claims_Sample_1A.csv",
    "data/raw/old/DE1_0_2008_to_2010_Carrier_Claims_Sample_1B.csv",
]
NEW_CARRIER = [
    "data/raw/new/DE1_0_2008_to_2010_Carrier_Claims_Sample_1A_NEWSYSTEM.csv",
    "data/raw/new/DE1_0_2008_to_2010_Carrier_Claims_Sample_1B_NEWSYSTEM.csv",
]

# --- beneficiary columns ---
BENE_KEY = "DESYNPUF_ID"
BENE_DATE_COLS = ["BENE_BIRTH_DT", "BENE_DEATH_DT"]
# everything that isn't the key — used for the ZZ-mutation payload fingerprint
# and for field-level comparison. Filled from the live header in etl.py.

# Demographic / categorical beneficiary fields (compared as exact strings).
BENE_DEMO_COLS = [
    "BENE_SEX_IDENT_CD", "BENE_RACE_CD", "BENE_ESRD_IND",
    "SP_STATE_CODE", "BENE_COUNTY_CD",
]
BENE_CHRONIC_COLS = [
    "SP_ALZHDMTA", "SP_CHF", "SP_CHRNKIDN", "SP_CNCR", "SP_COPD", "SP_DEPRESSN",
    "SP_DIABETES", "SP_ISCHMCHT", "SP_OSTEOPRS", "SP_RA_OA", "SP_STRKETIA",
]
BENE_COVERAGE_COLS = [
    "BENE_HI_CVRAGE_TOT_MONS", "BENE_SMI_CVRAGE_TOT_MONS",
    "BENE_HMO_CVRAGE_TOT_MONS", "PLAN_CVRG_MOS_NUM",
]
BENE_MONEY_COLS = [
    "MEDREIMB_IP", "BENRES_IP", "PPPYMT_IP",
    "MEDREIMB_OP", "BENRES_OP", "PPPYMT_OP",
    "MEDREIMB_CAR", "BENRES_CAR", "PPPYMT_CAR",
]

# --- carrier claim columns ---
CLAIM_KEY = "CLM_ID"
CARRIER_BENE_KEY = "DESYNPUF_ID"
CLAIM_DATE_COLS = ["CLM_FROM_DT", "CLM_THRU_DT"]
CLAIM_DX_COLS = [f"ICD9_DGNS_CD_{i}" for i in range(1, 9)]  # 8 claim-level dx codes

# 13 line items; each money group has columns _1.._13. Claim-level money is the
# row-wise sum of the 13 line values (DE-SynPUF carrier files have no single
# claim-payment column).
N_LINES = 13
LINE_MONEY_GROUPS = {
    "clm_pmt_amt": "LINE_NCH_PMT_AMT",               # NCH line payment -> claim payment
    "clm_alowd_amt": "LINE_ALOWD_CHRG_AMT",          # allowed charge
    "clm_ddctbl_amt": "LINE_BENE_PTB_DDCTBL_AMT",    # Part B deductible
    "clm_coinsrnc_amt": "LINE_COINSRNC_AMT",         # coinsurance
    "clm_prmry_pyr_amt": "LINE_BENE_PRMRY_PYR_PD_AMT",  # primary payer paid
}
LINE_HCPCS = "HCPCS_CD"  # HCPCS_CD_1.._13


def sum_money_expr(prefix: str, cast: str = "DECIMAL(12,2)") -> str:
    """Row-wise sum of LINE_<prefix>_1..13, casting each cell and treating
    unparseable/empty as 0. Returns a SQL scalar expression."""
    parts = [f"COALESCE(TRY_CAST(NULLIF(\"{prefix}_{i}\", '') AS {cast}), 0)"
             for i in range(1, N_LINES + 1)]
    return "(" + " + ".join(parts) + ")"


def count_lines_expr() -> str:
    """Number of populated line items on the claim (non-empty HCPCS code)."""
    parts = [f"(CASE WHEN NULLIF(\"{LINE_HCPCS}_{i}\", '') IS NOT NULL THEN 1 ELSE 0 END)"
             for i in range(1, N_LINES + 1)]
    return "(" + " + ".join(parts) + ")"


def parse_date_expr(col: str) -> str:
    """YYYYMMDD string -> DATE, NULL if unparseable. Non-destructive: raw kept."""
    return f"TRY_CAST(TRY_STRPTIME(NULLIF(\"{col}\", ''), '%Y%m%d') AS DATE)"


# DE-SynPUF canonical key formats (measured against OLD data).
RE_DESYNPUF = r"^[0-9A-F]{16}$"
RE_CLM_ID = r"^[0-9]{15}$"
