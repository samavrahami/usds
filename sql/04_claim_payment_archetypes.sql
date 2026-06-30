-- Classify each mis-paid claim into a payment-error archetype and quantify impact.
WITH d AS (
    SELECT o.clm_id, o.clm_pmt_amt AS old_pmt, n.clm_pmt_amt AS new_pmt,
           (n.clm_pmt_amt - o.clm_pmt_amt) AS delta
    FROM old_claim o JOIN new_claim n USING (clm_id)
    WHERE o.clm_pmt_amt IS DISTINCT FROM n.clm_pmt_amt
)
SELECT
    CASE
      WHEN old_pmt = 0 AND new_pmt <> 0 THEN 'phantom_pay_on_$0_claim'
      WHEN new_pmt = 0 AND old_pmt <> 0 THEN 'zeroed_to_$0'
      WHEN round(new_pmt / old_pmt, 4) = 0.9000 THEN 'scale_0.90x (10% underpay)'
      WHEN round(new_pmt / old_pmt, 4) = 1.1000 THEN 'scale_1.10x (10% overpay)'
      WHEN delta = 5.00 THEN 'fixed_+$5'
      WHEN delta = -5.00 THEN 'fixed_-$5'
      ELSE 'other'
    END AS archetype,
    count(*) AS claims,
    round(sum(delta), 2) AS net_delta
FROM d GROUP BY 1 ORDER BY claims DESC;
