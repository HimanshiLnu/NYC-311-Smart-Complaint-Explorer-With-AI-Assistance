-- =====================================================================
-- schema.sql -- NYC 311 Smart Complaint Explorer, database schema
-- =====================================================================
--
-- Database: nyc311 (PostgreSQL, local instance -- see README.md for
-- connection settings).
--
-- Data sources (nothing here is simulated):
--   1. NYC 311 Service Requests -- NYC Open Data (Socrata API)
--      https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9
--   2. Daily weather, Central Park station GHCND:USW00094728 -- NOAA CDO
--      https://www.ncdc.noaa.gov/cdo-web/
-- Pulled, cleaned, geo-enriched (borough + major area assigned by
-- spatially matching lat/lng against NYC neighborhood boundaries) and
-- merged by date outside the database (see scripts/ and README.md's
-- Data pipeline section), then loaded via COPY.
--
-- Extension used: pgvector, for the VECTOR type and <-> distance operator
-- used by problem_detail_embeddings below (semantic search).
--
-- To apply:
--   1. createdb nyc311
--   2. psql -U postgres -d nyc311 -f schema.sql
--   3. load data (see README.md, this file is structure only)
--   4. python embed_complaints.py
--
-- This is the "Till Now" (all rows) schema. Every view also has a
-- 2025-scoped twin (e.g. kpi_summary_2025) for the dashboard's toggle --
-- same logic plus a created_timestamp < '2026-01-01' filter, defined in
-- scripts/create_2025_scoped_views.sql instead of duplicated here.
-- =====================================================================


-- ---------------------------------------------------------------------
-- Extension
-- ---------------------------------------------------------------------
CREATE EXTENSION IF NOT EXISTS vector;


-- ---------------------------------------------------------------------
-- staging_311 -- one row per 311 complaint, joined with same-day weather
-- at load time. Kept as one wide table rather than normalized, since the
-- views below are the real query surface and read performance mattered
-- more than avoiding a bit of redundancy.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS staging_311 (
    -- identity
    unique_key                     BIGINT PRIMARY KEY,             -- 311 request ID

    -- complaint timing
    created_date                   TIMESTAMP,                      -- always midnight, don't use for time-of-day
    created_time                   TIME,                           -- time of day filed
    created_timestamp              TIMESTAMP,                      -- real created date+time, use this one
    closed_date                    TIMESTAMP,                      -- null if still open
    resolution_action_updated_date TIMESTAMP,                      -- last resolution status update
    closeddate_tableau             TIMESTAMP,                      -- source field, "0" sentinels cleaned to NULL

    -- complaint classification
    agency                         VARCHAR(20),                    -- e.g. "NYPD", "HPD", "DOT"
    agency_name                    VARCHAR(255),
    complaint_type                 VARCHAR(255),                   -- coarse category
    problem_detail                 TEXT,                           -- fine-grained sub-type, what embeddings match on
    status                         VARCHAR(50),                    -- "Closed", "Open", etc.
    resolution_description         TEXT,

    -- location
    location_type                  VARCHAR(100),
    address_type                   VARCHAR(100),
    latitude                       DOUBLE PRECISION,
    longitude                      DOUBLE PRECISION,
    borough                        VARCHAR(100),                   -- assigned during geo-enrichment
    nyc_major_area                 VARCHAR(100),                   -- e.g. "Northeast Bronx", assigned via spatial join
    open_data_channel_type         VARCHAR(100),                   -- "PHONE", "ONLINE", "MOBILE"

    -- same-day weather (Central Park station)
    weather_date                   DATE,
    temp_avg                       DOUBLE PRECISION,                -- backfilled from (max+min)/2 for a few recent dates
    temp_max                       DOUBLE PRECISION,
    temp_min                       DOUBLE PRECISION,
    precipitation                  DOUBLE PRECISION,                -- inches
    snowfall                       DOUBLE PRECISION,                -- inches
    avg_wind_speed                 DOUBLE PRECISION,
    wind_speed_2min                DOUBLE PRECISION,
    wind_speed_5sec                DOUBLE PRECISION,
    fog                            BOOLEAN,
    heavy_fog                      BOOLEAN,                        -- source data is really 0/1/2 intensity, see notes below
    thunder                        BOOLEAN,
    hail                           BOOLEAN,
    smoke_haze                     BOOLEAN
);

-- derived / computed columns

-- resolution_time_hours: computed automatically, never written to
-- directly. this was the source of an early bug -- an earlier version
-- computed it from created_date (always midnight) instead of
-- created_timestamp, which inflated median resolution time to a bogus
-- 23.00 hours. switching to created_timestamp fixed it to 4.39 hours.
ALTER TABLE staging_311
  ADD COLUMN IF NOT EXISTS resolution_time_hours DOUBLE PRECISION
    GENERATED ALWAYS AS (
      CASE WHEN closed_date IS NOT NULL
        THEN EXTRACT(EPOCH FROM (closed_date - created_timestamp)) / 3600.0
        ELSE NULL END
    ) STORED;

-- these four are real generated columns on staging_311, used by several
-- views below. reconstructed here to match how they're actually used
-- throughout the code (not copy-pasted from an original migration file,
-- since that wasn't kept around, but functionally the same).
ALTER TABLE staging_311
  ADD COLUMN IF NOT EXISTS complaint_month SMALLINT
    GENERATED ALWAYS AS ( EXTRACT(MONTH FROM created_timestamp)::smallint ) STORED;

ALTER TABLE staging_311
  ADD COLUMN IF NOT EXISTS complaint_season VARCHAR(10)
    GENERATED ALWAYS AS (
      CASE EXTRACT(MONTH FROM created_timestamp)::int
        WHEN 12 THEN 'Winter' WHEN 1 THEN 'Winter' WHEN 2 THEN 'Winter'
        WHEN 3  THEN 'Spring' WHEN 4 THEN 'Spring' WHEN 5 THEN 'Spring'
        WHEN 6  THEN 'Summer' WHEN 7 THEN 'Summer' WHEN 8 THEN 'Summer'
        ELSE 'Fall'
      END
    ) STORED;

ALTER TABLE staging_311
  ADD COLUMN IF NOT EXISTS day_night VARCHAR(5)
    GENERATED ALWAYS AS (
      CASE WHEN created_time >= TIME '06:00:00' AND created_time < TIME '18:00:00'
        THEN 'Day' ELSE 'Night' END
    ) STORED;

-- computed straight from closed_date/created_timestamp rather than from
-- resolution_time_hours -- Postgres doesn't allow a generated column to
-- reference another generated column, so it can't reuse that one here
ALTER TABLE staging_311
  ADD COLUMN IF NOT EXISTS resolved_within_48h BOOLEAN
    GENERATED ALWAYS AS (
      CASE WHEN closed_date IS NULL THEN NULL
           ELSE (EXTRACT(EPOCH FROM (closed_date - created_timestamp)) / 3600.0) <= 48 END
    ) STORED;


-- ---------------------------------------------------------------------
-- Indexes. Only on columns that EXPLAIN ANALYZE actually showed a
-- benefit for -- borough, for example, is ~20-30% of the table so an
-- index on it ended up slower than a plain sequential scan.
-- ---------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_311_created_date   ON staging_311 (created_date);
CREATE INDEX IF NOT EXISTS idx_311_borough        ON staging_311 (borough);
CREATE INDEX IF NOT EXISTS idx_311_complaint_type ON staging_311 (complaint_type);
CREATE INDEX IF NOT EXISTS idx_311_major_area     ON staging_311 (nyc_major_area);


-- ---------------------------------------------------------------------
-- problem_detail_embeddings -- one vector per distinct problem_detail
-- value (not one per row), populated by embed_complaints.py using
-- all-MiniLM-L6-v2. Queried via pgvector's <-> operator in
-- nyc311_mcp_server.py::search_complaints_by_meaning().
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS problem_detail_embeddings (
    problem_detail TEXT PRIMARY KEY,
    embedding      VECTOR(384)
);


-- =====================================================================
-- Dashboard views ("Till Now" scope, every row through today). Each also
-- has a 2025-scoped twin in scripts/create_2025_scoped_views.sql. These
-- ten names are the exact allowlist in nyc311_mcp_server.py.
-- =====================================================================

-- kpi_summary: headline totals at the top of the dashboard. materialized
-- because of the percentile calc over the full table.
DROP MATERIALIZED VIEW IF EXISTS kpi_summary;
CREATE MATERIALIZED VIEW kpi_summary AS
WITH area_rank AS (
    SELECT nyc_major_area, COUNT(*) AS cnt,
           ROW_NUMBER() OVER (ORDER BY COUNT(*) DESC) AS rn
    FROM staging_311
    GROUP BY nyc_major_area
)
SELECT
    (SELECT COUNT(*) FROM staging_311) AS total_complaints,
    (SELECT ROUND((100.0 * SUM(CASE WHEN resolved_within_48h THEN 1 ELSE 0 END))
            / NULLIF(SUM(CASE WHEN resolved_within_48h IS NOT NULL THEN 1 ELSE 0 END), 0), 2)
       FROM staging_311) AS pct_resolved_within_48h,
    (SELECT ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY resolution_time_hours)::numeric, 2)
       FROM staging_311) AS median_resolution_hours,
    (SELECT nyc_major_area FROM area_rank WHERE rn = 1) AS hotspot_area;

-- borough_volume: total complaints per borough
CREATE OR REPLACE VIEW borough_volume AS
SELECT borough, COUNT(*) AS total_complaints
FROM staging_311
GROUP BY borough
ORDER BY total_complaints DESC;

-- monthly_seasonal_trends: monthly/seasonal volume per borough
DROP MATERIALIZED VIEW IF EXISTS monthly_seasonal_trends;
CREATE MATERIALIZED VIEW monthly_seasonal_trends AS
SELECT complaint_month, complaint_season, borough, COUNT(*) AS total_complaints
FROM staging_311
GROUP BY complaint_month, complaint_season, borough
ORDER BY complaint_month, borough;

-- complaint_vs_temperature: monthly volume vs avg temperature, all types
DROP MATERIALIZED VIEW IF EXISTS complaint_vs_temperature;
CREATE MATERIALIZED VIEW complaint_vs_temperature AS
SELECT complaint_month, COUNT(*) AS total_complaints,
       ROUND(AVG(temp_avg)::numeric, 1) AS avg_monthly_temp
FROM staging_311
GROUP BY complaint_month
ORDER BY complaint_month;

-- complaint_vs_temperature_by_type: same temp line, split into two types
-- with opposite seasonal patterns (heat/hot-water vs street noise)
CREATE OR REPLACE VIEW complaint_vs_temperature_by_type AS
SELECT
    complaint_month,
    COUNT(*) FILTER (WHERE complaint_type = 'HEAT/HOT WATER')          AS heat_hot_water_complaints,
    COUNT(*) FILTER (WHERE complaint_type = 'Noise - Street/Sidewalk') AS street_noise_complaints,
    ROUND(AVG(temp_avg)::numeric, 1) AS avg_monthly_temp
FROM staging_311
GROUP BY complaint_month
ORDER BY complaint_month;

-- day_night_distribution: complaint-type counts, day vs night
DROP MATERIALIZED VIEW IF EXISTS day_night_distribution;
CREATE MATERIALIZED VIEW day_night_distribution AS
SELECT day_night, complaint_type, COUNT(*) AS total_complaints
FROM staging_311
GROUP BY day_night, complaint_type
ORDER BY day_night, COUNT(*) DESC;

-- bottleneck_analysis: per-area volume, median resolution time, top type
DROP MATERIALIZED VIEW IF EXISTS bottleneck_analysis;
CREATE MATERIALIZED VIEW bottleneck_analysis AS
WITH area_stats AS (
    SELECT nyc_major_area, borough,
           COUNT(*) AS total_complaints,
           ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY resolution_time_hours)::numeric, 2) AS median_resolution_hours
    FROM staging_311
    GROUP BY nyc_major_area, borough
), top_types AS (
    SELECT nyc_major_area, complaint_type,
           ROW_NUMBER() OVER (PARTITION BY nyc_major_area ORDER BY COUNT(*) DESC) AS rn
    FROM staging_311
    GROUP BY nyc_major_area, complaint_type
)
SELECT a.nyc_major_area, a.borough, a.total_complaints, a.median_resolution_hours,
       t.complaint_type AS top_complaint_type
FROM area_stats a
JOIN top_types t ON t.nyc_major_area = a.nyc_major_area AND t.rn = 1
ORDER BY a.total_complaints DESC;

-- area_agency_heatmap: complaint counts per (area, agency) pair
DROP MATERIALIZED VIEW IF EXISTS area_agency_heatmap;
CREATE MATERIALIZED VIEW area_agency_heatmap AS
SELECT nyc_major_area, agency, COUNT(*) AS complaint_count
FROM staging_311
GROUP BY nyc_major_area, agency
ORDER BY nyc_major_area, agency;

-- service_performance_summary: resolution performance per (type, agency)
DROP MATERIALIZED VIEW IF EXISTS service_performance_summary;
CREATE MATERIALIZED VIEW service_performance_summary AS
WITH type_agency_stats AS (
    SELECT complaint_type, agency,
           COUNT(*) AS total_complaints,
           ROUND((100.0 * SUM(CASE WHEN resolved_within_48h THEN 1 ELSE 0 END))
                 / NULLIF(SUM(CASE WHEN resolved_within_48h IS NOT NULL THEN 1 ELSE 0 END), 0), 2) AS pct_resolved_within_48h,
           ROUND(PERCENTILE_CONT(0.5)  WITHIN GROUP (ORDER BY resolution_time_hours)::numeric, 2) AS median_resolution_hours,
           ROUND(PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY resolution_time_hours)::numeric, 2) AS p75_resolution_hours
    FROM staging_311
    GROUP BY complaint_type, agency
), region_counts AS (
    SELECT complaint_type, agency, nyc_major_area,
           COUNT(*) AS region_count,
           ROW_NUMBER() OVER (PARTITION BY complaint_type, agency ORDER BY COUNT(*) DESC) AS rn
    FROM staging_311
    GROUP BY complaint_type, agency, nyc_major_area
)
SELECT t.complaint_type, t.agency, t.total_complaints, t.pct_resolved_within_48h,
       t.median_resolution_hours, t.p75_resolution_hours,
       ROUND(100.0 * r.region_count / t.total_complaints, 2) AS top_region_share_pct
FROM type_agency_stats t
JOIN region_counts r
  ON r.complaint_type = t.complaint_type AND r.agency = t.agency AND r.rn = 1;

-- area_locations: one row per major area, avg coords + total count, used
-- for the map markers
CREATE OR REPLACE VIEW area_locations AS
SELECT
    nyc_major_area, borough,
    ROUND(AVG(latitude)::numeric, 5)  AS avg_latitude,
    ROUND(AVG(longitude)::numeric, 5) AS avg_longitude,
    COUNT(*) AS total_complaints
FROM staging_311
WHERE latitude IS NOT NULL AND longitude IS NOT NULL
GROUP BY nyc_major_area, borough
ORDER BY total_complaints DESC;


-- =====================================================================
-- Post-load sanity checks (run manually)
-- =====================================================================
-- SELECT COUNT(*), MIN(created_date), MAX(created_date) FROM staging_311;
-- SELECT COUNT(*) FROM staging_311 WHERE weather_date IS NULL;
-- SELECT total_complaints, pct_resolved_within_48h, median_resolution_hours,
--        hotspot_area FROM kpi_summary;
--   -- Till Now: 5,281,230 total rows; 2025-only baseline (kpi_summary_2025)
--   -- should be exactly 3,098,017 total, 75.69% resolved within 48h,
--   -- 4.39h median, "Northeast Bronx" hotspot.
