-- Claims whose payment differs. Claim payment = sum of the 13 LINE_NCH_PMT_AMT_*
-- line columns (DE-SynPUF carrier files have no claim-level payment column);
-- that sum is materialised as clm_pmt_amt during ETL. Money compared as DECIMAL.
SELECT
    count(*) FILTER (WHERE o.clm_pmt_amt IS DISTINCT FROM n.clm_pmt_amt)                 AS claims_mispaid,
    round(sum(n.clm_pmt_amt - o.clm_pmt_amt)
          FILTER (WHERE o.clm_pmt_amt IS DISTINCT FROM n.clm_pmt_amt), 2)               AS net_dollar_delta,
    round(sum(abs(n.clm_pmt_amt - o.clm_pmt_amt))
          FILTER (WHERE o.clm_pmt_amt IS DISTINCT FROM n.clm_pmt_amt), 2)               AS gross_dollar_delta,
    count(*) FILTER (WHERE n.clm_pmt_amt > o.clm_pmt_amt)                                AS overpaid,
    count(*) FILTER (WHERE n.clm_pmt_amt < o.clm_pmt_amt)                                AS underpaid
FROM old_claim o JOIN new_claim n USING (clm_id);
