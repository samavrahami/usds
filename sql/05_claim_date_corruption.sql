-- Date integrity in the new carrier data: unparseable (impossible) dates,
-- parseable-but-out-of-range years, and thru-before-from.
SELECT
    count(*) FILTER (WHERE clm_from_dt_unparseable OR clm_thru_dt_unparseable)        AS unparseable,
    count(*) FILTER (WHERE clm_from_dt IS NOT NULL
                       AND (year(clm_from_dt) < 2008 OR year(clm_from_dt) > 2010))    AS from_out_of_range,
    count(*) FILTER (WHERE clm_from_dt IS NOT NULL AND clm_thru_dt IS NOT NULL
                       AND clm_thru_dt < clm_from_dt)                                 AS thru_before_from
FROM new_claim;
