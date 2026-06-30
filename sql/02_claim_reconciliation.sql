-- Carrier claim completeness: matched / dropped / fabricated, on CLM_ID.
SELECT
    CASE WHEN o.clm_id IS NULL THEN 'phantom_in_new'
         WHEN n.clm_id IS NULL THEN 'missing_from_new'
         ELSE 'matched' END AS match_type,
    count(*) AS claims
FROM old_claim o
FULL OUTER JOIN new_claim n USING (clm_id)
GROUP BY 1
ORDER BY claims DESC;
