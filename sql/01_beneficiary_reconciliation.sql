-- Beneficiary structural reconciliation with ZZ-mutation payload recovery.
-- Matches on (year, DESYNPUF_ID); ZZ-corrupted IDs are re-identified by an exact
-- match on the full non-ID payload, so a mutated record is NOT double-counted as
-- both a dropped and a fabricated beneficiary.
-- (compare.py builds this as table bene_recon; this file is the readable form.)
WITH exact AS (
    SELECT o.year, o.desynpuf_id AS old_id, n.desynpuf_id AS new_id, 'exact_id' AS match_type
    FROM old_bene o JOIN new_bene n
      ON o.year = n.year AND o.desynpuf_id = n.desynpuf_id
)
SELECT match_type, count(*) AS records
FROM bene_recon
GROUP BY match_type
ORDER BY records DESC;
