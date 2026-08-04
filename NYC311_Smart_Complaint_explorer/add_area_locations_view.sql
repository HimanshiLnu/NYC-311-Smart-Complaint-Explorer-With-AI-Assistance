-- View for the map card: one row per NYC major area, average coordinates
-- (marker position) and total complaint count (marker size). Cheap enough
-- as a plain VIEW, no need to materialize.
--
-- Run once:
--   psql -U postgres -d nyc311 -f add_area_locations_view.sql

CREATE OR REPLACE VIEW area_locations AS
SELECT
    nyc_major_area,
    borough,
    ROUND(AVG(latitude)::numeric, 5)  AS avg_latitude,
    ROUND(AVG(longitude)::numeric, 5) AS avg_longitude,
    COUNT(*) AS total_complaints
FROM staging_311
WHERE latitude IS NOT NULL
  AND longitude IS NOT NULL
GROUP BY nyc_major_area, borough
ORDER BY total_complaints DESC;

-- Quick sanity check after creating it:
-- SELECT * FROM area_locations LIMIT 5;
-- Expect ~53 rows (one per nyc_major_area), each with a lat/lng roughly
-- inside NYC (latitude ~40.5-40.9, longitude ~-74.25 to -73.7).
