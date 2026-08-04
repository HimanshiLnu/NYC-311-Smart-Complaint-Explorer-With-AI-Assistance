-- Creates a "_2025" copy of each dashboard view/materialized view, scoped
-- to WHERE created_timestamp < '2026-01-01'. The existing, unsuffixed views
-- stay exactly as they are and are the "Till Now" option now that the 2026
-- gap data is loaded into staging_311 (5,281,230 rows total).
--
-- Corrected from the original template: 00_get_view_definitions.sql only
-- checked pg_views for 5 of these names and assumed they were plain VIEWs.
-- In reality kpi_summary, monthly_seasonal_trends, complaint_vs_temperature,
-- day_night_distribution, and area_agency_heatmap are all MATERIALIZED
-- VIEWs (confirmed via pg_matviews) -- only borough_volume, area_locations,
-- and complaint_vs_temperature_by_type are plain views. Also added
-- service_performance_summary_2025, which was missing from the original
-- plan entirely despite service_performance_summary being one of the 10
-- allowlisted dashboard views in nyc311_mcp_server.py.
--
-- Every definition below is the verbatim aggregate logic pulled straight
-- from pg_views/pg_matviews (via 00_get_view_definitions.sql and direct
-- pg_matviews queries), with created_timestamp < '2026-01-01' added at
-- each independent `FROM staging_311` scan -- several of these views have
-- more than one (CTEs, scalar subqueries), so the filter had to be added
-- in more than one place per view, not just once at the top.
--
-- Run with:
--   psql -U postgres -d nyc311 -f scripts/create_2025_scoped_views.sql
--
-- Safe to re-run: every materialized view is dropped first (Postgres has no
-- CREATE OR REPLACE MATERIALIZED VIEW), and the 3 plain views already use
-- CREATE OR REPLACE. Re-running produces identical views, since none of
-- this data changes -- the 2026 gap load only appends rows with
-- created_timestamp >= '2026-01-01', which every one of these excludes.
--
-- After creating these, restart the bridge so nyc311_mcp_server.py's
-- get_dashboard_data(dataset="2025") stops returning "does not exist yet"
-- for these view names.

-- ---------------------------------------------------------------------
-- kpi_summary_2025 (MATERIALIZED VIEW) -- 4 independent staging_311 scans
-- (1 CTE + 3 scalar subqueries), each needs its own filter.
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS kpi_summary_2025;
CREATE MATERIALIZED VIEW kpi_summary_2025 AS
WITH area_rank AS (
    SELECT staging_311.nyc_major_area,
        count(*) AS cnt,
        row_number() OVER (ORDER BY (count(*)) DESC) AS rn
       FROM staging_311
      WHERE created_timestamp < '2026-01-01'
      GROUP BY staging_311.nyc_major_area
    )
SELECT ( SELECT count(*) AS count
           FROM staging_311
          WHERE created_timestamp < '2026-01-01') AS total_complaints,
    ( SELECT round(((100.0 * (sum(
                CASE
                    WHEN staging_311.resolved_within_48h THEN 1
                    ELSE 0
                END))::numeric) / (NULLIF(sum(
                CASE
                    WHEN (staging_311.resolved_within_48h IS NOT NULL) THEN 1
                    ELSE 0
                END), 0))::numeric), 2) AS round
           FROM staging_311
          WHERE created_timestamp < '2026-01-01') AS pct_resolved_within_48h,
    ( SELECT round((percentile_cont((0.5)::double precision) WITHIN GROUP (ORDER BY staging_311.resolution_time_hours))::numeric, 2) AS round
           FROM staging_311
          WHERE created_timestamp < '2026-01-01') AS median_resolution_hours,
    ( SELECT area_rank.nyc_major_area
           FROM area_rank
          WHERE (area_rank.rn = 1)) AS hotspot_area;

-- ---------------------------------------------------------------------
-- borough_volume_2025 (VIEW)
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW borough_volume_2025 AS
SELECT borough,
    count(*) AS total_complaints
   FROM staging_311
  WHERE created_timestamp < '2026-01-01'
  GROUP BY borough
  ORDER BY (count(*)) DESC;

-- ---------------------------------------------------------------------
-- monthly_seasonal_trends_2025 (MATERIALIZED VIEW)
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS monthly_seasonal_trends_2025;
CREATE MATERIALIZED VIEW monthly_seasonal_trends_2025 AS
SELECT complaint_month,
    complaint_season,
    borough,
    count(*) AS total_complaints
   FROM staging_311
  WHERE created_timestamp < '2026-01-01'
  GROUP BY complaint_month, complaint_season, borough
  ORDER BY complaint_month, borough;

-- ---------------------------------------------------------------------
-- complaint_vs_temperature_2025 (MATERIALIZED VIEW)
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS complaint_vs_temperature_2025;
CREATE MATERIALIZED VIEW complaint_vs_temperature_2025 AS
SELECT complaint_month,
    count(*) AS total_complaints,
    round((avg(temp_avg))::numeric, 1) AS avg_monthly_temp
   FROM staging_311
  WHERE created_timestamp < '2026-01-01'
  GROUP BY complaint_month
  ORDER BY complaint_month;

-- ---------------------------------------------------------------------
-- complaint_vs_temperature_by_type_2025 (VIEW) -- exact copy of
-- add_complaint_vs_temperature_by_type_view.sql's logic
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW complaint_vs_temperature_by_type_2025 AS
SELECT
    complaint_month,
    COUNT(*) FILTER (WHERE complaint_type = 'HEAT/HOT WATER')          AS heat_hot_water_complaints,
    COUNT(*) FILTER (WHERE complaint_type = 'Noise - Street/Sidewalk') AS street_noise_complaints,
    ROUND(AVG(temp_avg)::numeric, 1) AS avg_monthly_temp
FROM staging_311
WHERE created_timestamp < '2026-01-01'
GROUP BY complaint_month
ORDER BY complaint_month;

-- ---------------------------------------------------------------------
-- day_night_distribution_2025 (MATERIALIZED VIEW)
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS day_night_distribution_2025;
CREATE MATERIALIZED VIEW day_night_distribution_2025 AS
SELECT day_night,
    complaint_type,
    count(*) AS total_complaints
   FROM staging_311
  WHERE created_timestamp < '2026-01-01'
  GROUP BY day_night, complaint_type
  ORDER BY day_night, (count(*)) DESC;

-- ---------------------------------------------------------------------
-- bottleneck_analysis_2025 (MATERIALIZED VIEW) -- 2 independent
-- staging_311 scans (area_stats CTE, top_types CTE), each needs its own
-- filter.
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS bottleneck_analysis_2025;
CREATE MATERIALIZED VIEW bottleneck_analysis_2025 AS
WITH area_stats AS (
    SELECT staging_311.nyc_major_area,
        staging_311.borough,
        count(*) AS total_complaints,
        round((percentile_cont((0.5)::double precision) WITHIN GROUP (ORDER BY staging_311.resolution_time_hours))::numeric, 2) AS median_resolution_hours
       FROM staging_311
      WHERE created_timestamp < '2026-01-01'
      GROUP BY staging_311.nyc_major_area, staging_311.borough
    ), top_types AS (
    SELECT staging_311.nyc_major_area,
        staging_311.complaint_type,
        row_number() OVER (PARTITION BY staging_311.nyc_major_area ORDER BY (count(*)) DESC) AS rn
       FROM staging_311
      WHERE created_timestamp < '2026-01-01'
      GROUP BY staging_311.nyc_major_area, staging_311.complaint_type
    )
SELECT a.nyc_major_area,
    a.borough,
    a.total_complaints,
    a.median_resolution_hours,
    t.complaint_type AS top_complaint_type
   FROM (area_stats a
     JOIN top_types t ON ((((t.nyc_major_area)::text = (a.nyc_major_area)::text) AND (t.rn = 1))))
  ORDER BY a.total_complaints DESC;

-- ---------------------------------------------------------------------
-- area_agency_heatmap_2025 (MATERIALIZED VIEW)
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS area_agency_heatmap_2025;
CREATE MATERIALIZED VIEW area_agency_heatmap_2025 AS
SELECT nyc_major_area,
    agency,
    count(*) AS complaint_count
   FROM staging_311
  WHERE created_timestamp < '2026-01-01'
  GROUP BY nyc_major_area, agency
  ORDER BY nyc_major_area, agency;

-- ---------------------------------------------------------------------
-- service_performance_summary_2025 (MATERIALIZED VIEW) -- not in the
-- original plan at all; added for consistency with the other 9 allowlisted
-- views. 2 independent staging_311 scans (type_agency_stats CTE,
-- region_counts CTE), each needs its own filter.
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS service_performance_summary_2025;
CREATE MATERIALIZED VIEW service_performance_summary_2025 AS
WITH type_agency_stats AS (
    SELECT staging_311.complaint_type,
        staging_311.agency,
        count(*) AS total_complaints,
        round(((100.0 * (sum(
            CASE
                WHEN staging_311.resolved_within_48h THEN 1
                ELSE 0
            END))::numeric) / (NULLIF(sum(
            CASE
                WHEN (staging_311.resolved_within_48h IS NOT NULL) THEN 1
                ELSE 0
            END), 0))::numeric), 2) AS pct_resolved_within_48h,
        round((percentile_cont((0.5)::double precision) WITHIN GROUP (ORDER BY staging_311.resolution_time_hours))::numeric, 2) AS median_resolution_hours,
        round((percentile_cont((0.75)::double precision) WITHIN GROUP (ORDER BY staging_311.resolution_time_hours))::numeric, 2) AS p75_resolution_hours
       FROM staging_311
      WHERE created_timestamp < '2026-01-01'
      GROUP BY staging_311.complaint_type, staging_311.agency
    ), region_counts AS (
    SELECT staging_311.complaint_type,
        staging_311.agency,
        staging_311.nyc_major_area,
        count(*) AS region_count,
        row_number() OVER (PARTITION BY staging_311.complaint_type, staging_311.agency ORDER BY (count(*)) DESC) AS rn
       FROM staging_311
      WHERE created_timestamp < '2026-01-01'
      GROUP BY staging_311.complaint_type, staging_311.agency, staging_311.nyc_major_area
    )
SELECT t.complaint_type,
    t.agency,
    t.total_complaints,
    t.pct_resolved_within_48h,
    t.median_resolution_hours,
    t.p75_resolution_hours,
    round(((100.0 * (r.region_count)::numeric) / (t.total_complaints)::numeric), 2) AS top_region_share_pct
   FROM (type_agency_stats t
     JOIN region_counts r ON ((((r.complaint_type)::text = (t.complaint_type)::text) AND ((r.agency)::text = (t.agency)::text) AND (r.rn = 1))));

-- ---------------------------------------------------------------------
-- area_locations_2025 (VIEW) -- exact copy of add_area_locations_view.sql's
-- logic
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW area_locations_2025 AS
SELECT
    nyc_major_area,
    borough,
    ROUND(AVG(latitude)::numeric, 5)  AS avg_latitude,
    ROUND(AVG(longitude)::numeric, 5) AS avg_longitude,
    COUNT(*) AS total_complaints
FROM staging_311
WHERE latitude IS NOT NULL
  AND longitude IS NOT NULL
  AND created_timestamp < '2026-01-01'
GROUP BY nyc_major_area, borough
ORDER BY total_complaints DESC;

-- Sanity check once this whole file has run:
-- SELECT (SELECT total_complaints FROM kpi_summary_2025) AS total_2025,
--        (SELECT total_complaints FROM kpi_summary) AS total_all_time;
-- total_2025 should be exactly 3,098,017 (this project's original,
-- already-verified baseline) -- not "roughly smaller," exactly equal --
-- since every 2025 row is untouched and the 2026 load only appended new
-- rows. total_all_time should reflect the post-load count (materialized,
-- so it needs REFRESH MATERIALIZED VIEW kpi_summary; first if this is run
-- right after the 2026 load).
