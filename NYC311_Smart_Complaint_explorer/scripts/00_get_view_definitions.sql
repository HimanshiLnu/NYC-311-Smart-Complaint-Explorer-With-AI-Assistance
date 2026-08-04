-- Prints the exact SQL behind every dashboard view/materialized view --
-- useful before writing any new scoped/derived copy of one, so you're
-- copying real aggregate logic (percentiles, FILTER clauses, join order)
-- rather than guessing at it. Guessing risks a copy that silently disagrees
-- with the original -- see the created_date vs created_timestamp mixup
-- that inflated median resolution time earlier in this project as an
-- example of what that kind of bug looks like.
--
-- Corrected from the original version of this script: it queried pg_views
-- for kpi_summary, monthly_seasonal_trends, complaint_vs_temperature,
-- day_night_distribution, and area_agency_heatmap, silently returning
-- nothing for all 5 -- they're actually MATERIALIZED VIEWs (confirmed via
-- pg_matviews), not plain views; only borough_volume, area_locations, and
-- complaint_vs_temperature_by_type are real VIEWs. Also added
-- service_performance_summary, which the original list omitted entirely.
--
-- Run with:
--   psql -U postgres -d nyc311 -f scripts/00_get_view_definitions.sql

SELECT
    'VIEW' AS kind,
    viewname AS name,
    definition
FROM pg_views
WHERE schemaname = 'public'
  AND viewname IN (
    'borough_volume',
    'area_locations',
    'complaint_vs_temperature_by_type'
  )

UNION ALL

SELECT
    'MATERIALIZED VIEW' AS kind,
    matviewname AS name,
    definition
FROM pg_matviews
WHERE schemaname = 'public'
  AND matviewname IN (
    'kpi_summary',
    'monthly_seasonal_trends',
    'complaint_vs_temperature',
    'day_night_distribution',
    'area_agency_heatmap',
    'bottleneck_analysis',
    'service_performance_summary'
  )

ORDER BY kind, name;
