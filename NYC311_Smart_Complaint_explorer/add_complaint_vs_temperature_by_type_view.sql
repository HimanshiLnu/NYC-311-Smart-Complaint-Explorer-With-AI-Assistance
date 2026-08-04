-- View for Card 4's stacked breakdown: monthly counts split into
-- HEAT/HOT WATER vs Noise - Street/Sidewalk (opposite seasonal patterns --
-- heat peaks in cold months, street noise in warm ones), plus the same
-- avg_monthly_temp used by complaint_vs_temperature.
--
-- Run once:
--   psql -U postgres -d nyc311 -f add_complaint_vs_temperature_by_type_view.sql

CREATE OR REPLACE VIEW complaint_vs_temperature_by_type AS
SELECT
    complaint_month,
    COUNT(*) FILTER (WHERE complaint_type = 'HEAT/HOT WATER')          AS heat_hot_water_complaints,
    COUNT(*) FILTER (WHERE complaint_type = 'Noise - Street/Sidewalk') AS street_noise_complaints,
    ROUND(AVG(temp_avg)::numeric, 1) AS avg_monthly_temp
FROM staging_311
GROUP BY complaint_month
ORDER BY complaint_month;

-- Quick sanity check after creating it:
-- SELECT * FROM complaint_vs_temperature_by_type ORDER BY complaint_month;
-- avg_monthly_temp should exactly match complaint_vs_temperature's values
-- (same AVG(temp_avg) over the same GROUP BY complaint_month -- the FILTER
-- clauses only change the two count columns, not the temperature average).
