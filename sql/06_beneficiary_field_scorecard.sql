-- Per-field mismatch count among matched beneficiaries (exact + ID-recovered).
-- Example for one field; compare.py iterates this across all value columns.
SELECT count(*) AS birth_date_mismatches
FROM bene_matched_pairs p
JOIN old_bene o ON p.year = o.year AND p.old_id = o.desynpuf_id
JOIN new_bene n ON p.year = n.year AND p.new_id = n.desynpuf_id
WHERE o.bene_birth_dt_raw IS DISTINCT FROM n.bene_birth_dt_raw;
