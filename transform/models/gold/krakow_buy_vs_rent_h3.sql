-- depends_on: {{ ref('int_listing_daily_state') }}
-- Hero map dataset for Preset deck.gl Polygon/GeoJSON maps:
-- Compares local rent vs sale economics per H3 res8/res9 cell in Krakow metro.
WITH latest_date AS (
    SELECT MAX(snapshot_date) AS max_date
    FROM {{ ref('int_listing_daily_state') }}
    WHERE is_latest_snapshot
),
active_unioned AS (
    SELECT 8 AS h3_resolution, s.h3_cell_res8 AS h3_cell, s.*
    FROM {{ ref('int_listing_daily_state') }} s
    WHERE s.is_latest_snapshot AND s.h3_cell_res8 IS NOT NULL
    UNION ALL
    SELECT 9 AS h3_resolution, s.h3_cell_res9 AS h3_cell, s.*
    FROM {{ ref('int_listing_daily_state') }} s
    WHERE s.is_latest_snapshot AND s.h3_cell_res9 IS NOT NULL
),
r30d_distinct AS (
    SELECT s.*
    FROM {{ ref('int_listing_daily_state') }} s
    CROSS JOIN latest_date ld
    WHERE s.snapshot_date BETWEEN CAST(ld.max_date - INTERVAL '29 days' AS DATE) AND ld.max_date
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY s.source, s.source_listing_id, s.mode
        ORDER BY s.snapshot_date DESC
    ) = 1
),
r30d_unioned AS (
    SELECT 8 AS h3_resolution, s.h3_cell_res8 AS h3_cell, s.*
    FROM r30d_distinct s
    WHERE s.h3_cell_res8 IS NOT NULL
    UNION ALL
    SELECT 9 AS h3_resolution, s.h3_cell_res9 AS h3_cell, s.*
    FROM r30d_distinct s
    WHERE s.h3_cell_res9 IS NOT NULL
),
active_hex_stats AS (
    SELECT
        h3_resolution,
        h3_cell,
        property_type,
        MAX(snapshot_date) AS snapshot_date,
        MODE(city) AS primary_city,
        MODE(district) AS primary_district,
        COUNT(*) FILTER (WHERE mode = 'rent') AS rent_listing_count,
        COUNT(*) FILTER (WHERE mode = 'sale') AS sale_listing_count,
        ROUND(MEDIAN(price_total) FILTER (WHERE mode = 'rent'), 0) AS rent_median_price_total,
        ROUND(MEDIAN(price_per_sqm) FILTER (WHERE mode = 'rent'), 2) AS rent_median_base_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.25) FILTER (WHERE mode = 'rent'), 2) AS rent_p25_base_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.75) FILTER (WHERE mode = 'rent'), 2) AS rent_p75_base_per_sqm,
        ROUND(MEDIAN(rent_additional_clean) FILTER (WHERE mode = 'rent'), 0) AS rent_median_additional,
        ROUND(MEDIAN(rent_total_monthly) FILTER (WHERE mode = 'rent'), 0) AS rent_median_total_monthly,
        ROUND(MEDIAN(rent_total_per_sqm) FILTER (WHERE mode = 'rent'), 2) AS rent_median_total_per_sqm,
        ROUND(MEDIAN(area_sqm) FILTER (WHERE mode = 'rent'), 1) AS rent_median_area_sqm,
        ROUND(MEDIAN(days_on_market) FILTER (WHERE mode = 'rent'), 1) AS rent_median_dom_days,
        ROUND(MEDIAN(price_total) FILTER (WHERE mode = 'sale'), 0) AS sale_median_price_total,
        ROUND(MEDIAN(price_per_sqm) FILTER (WHERE mode = 'sale'), 2) AS sale_median_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.25) FILTER (WHERE mode = 'sale'), 2) AS sale_p25_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.75) FILTER (WHERE mode = 'sale'), 2) AS sale_p75_per_sqm,
        ROUND(MEDIAN(area_sqm) FILTER (WHERE mode = 'sale'), 1) AS sale_median_area_sqm,
        ROUND(MEDIAN(days_on_market) FILTER (WHERE mode = 'sale'), 1) AS sale_median_dom_days,
        ROUND(
            100.0 * COUNT(*) FILTER (
                WHERE mode = 'sale' AND LOWER(TRIM(market_type)) IN ('pierwotny', 'primary')
            )
            / NULLIF(COUNT(*) FILTER (WHERE mode = 'sale' AND market_type IS NOT NULL), 0),
            1
        ) AS sale_primary_market_share_pct
    FROM active_unioned
    GROUP BY h3_resolution, h3_cell, property_type
),
r30d_hex_stats AS (
    SELECT
        h3_resolution,
        h3_cell,
        property_type,
        MODE(city) AS r30d_primary_city,
        MODE(district) AS r30d_primary_district,
        COUNT(*) FILTER (WHERE mode = 'rent') AS r30d_rent_count,
        COUNT(*) FILTER (WHERE mode = 'sale') AS r30d_sale_count,
        ROUND(MEDIAN(price_per_sqm) FILTER (WHERE mode = 'rent'), 2) AS r30d_rent_median_base_per_sqm,
        ROUND(MEDIAN(rent_total_per_sqm) FILTER (WHERE mode = 'rent'), 2) AS r30d_rent_median_total_per_sqm,
        ROUND(MEDIAN(price_per_sqm) FILTER (WHERE mode = 'sale'), 2) AS r30d_sale_median_per_sqm
    FROM r30d_unioned
    GROUP BY h3_resolution, h3_cell, property_type
),
combined AS (
    SELECT
        COALESCE(a.h3_resolution, r.h3_resolution) AS h3_resolution,
        COALESCE(a.h3_cell, r.h3_cell) AS h3_cell,
        COALESCE(a.property_type, r.property_type) AS property_type,
        COALESCE(a.snapshot_date, ld.max_date) AS snapshot_date,
        COALESCE(a.primary_city, r.r30d_primary_city) AS primary_city,
        COALESCE(a.primary_district, r.r30d_primary_district) AS primary_district,
        (COALESCE(a.primary_city, r.r30d_primary_city) = 'Kraków') AS is_krakow_city,
        g.parent_res8,
        g.center_lat,
        g.center_lon,
        g.polygon_lonlat_json,
        g.geojson_geometry,
        COALESCE(a.rent_listing_count, 0) AS rent_listing_count,
        COALESCE(a.sale_listing_count, 0) AS sale_listing_count,
        LEAST(COALESCE(a.rent_listing_count, 0), COALESCE(a.sale_listing_count, 0)) AS min_side_sample_count,
        (COALESCE(a.rent_listing_count, 0) >= 3 AND COALESCE(a.sale_listing_count, 0) >= 3) AS has_min_sample_3,
        (COALESCE(a.rent_listing_count, 0) >= 5 AND COALESCE(a.sale_listing_count, 0) >= 5) AS has_reliable_sample_5,
        CASE
            WHEN LEAST(COALESCE(a.rent_listing_count, 0), COALESCE(a.sale_listing_count, 0)) >= 10 THEN 'high (>=10)'
            WHEN LEAST(COALESCE(a.rent_listing_count, 0), COALESCE(a.sale_listing_count, 0)) >= 5 THEN 'medium (5-9)'
            WHEN LEAST(COALESCE(a.rent_listing_count, 0), COALESCE(a.sale_listing_count, 0)) >= 3 THEN 'exploratory (3-4)'
            ELSE 'insufficient (<3)'
        END AS sample_confidence_tier,
        a.rent_median_price_total,
        a.rent_median_base_per_sqm,
        a.rent_p25_base_per_sqm,
        a.rent_p75_base_per_sqm,
        a.rent_median_additional,
        a.rent_median_total_monthly,
        a.rent_median_total_per_sqm,
        a.rent_median_area_sqm,
        a.rent_median_dom_days,
        a.sale_median_price_total,
        a.sale_median_per_sqm,
        a.sale_p25_per_sqm,
        a.sale_p75_per_sqm,
        a.sale_median_area_sqm,
        a.sale_median_dom_days,
        a.sale_primary_market_share_pct,
        CASE
            WHEN COALESCE(a.rent_listing_count, 0) >= 3 AND COALESCE(a.sale_listing_count, 0) >= 3
            THEN ROUND(100.0 * (a.rent_median_base_per_sqm * 12.0) / NULLIF(a.sale_median_per_sqm, 0), 2)
            ELSE NULL
        END AS gross_rental_yield_pct,
        CASE
            WHEN COALESCE(a.rent_listing_count, 0) >= 3 AND COALESCE(a.sale_listing_count, 0) >= 3
            THEN ROUND(a.sale_median_per_sqm / NULLIF(a.rent_median_base_per_sqm * 12.0, 0), 1)
            ELSE NULL
        END AS price_to_rent_years,
        CASE
            WHEN COALESCE(a.rent_listing_count, 0) >= 3 AND COALESCE(a.sale_listing_count, 0) >= 3
            THEN ROUND(100.0 * (a.rent_median_total_per_sqm * 12.0) / NULLIF(a.sale_median_per_sqm, 0), 2)
            ELSE NULL
        END AS total_rent_to_sale_ratio_pct,
        ROUND(a.sale_median_per_sqm * 50.0, -3) AS est_50sqm_buy_price,
        ROUND(a.rent_median_base_per_sqm * 50.0, 0) AS est_50sqm_rent_base_monthly,
        ROUND(COALESCE(a.rent_median_total_per_sqm, a.rent_median_base_per_sqm) * 50.0, 0) AS est_50sqm_rent_total_monthly,
        COALESCE(r.r30d_rent_count, 0) AS r30d_rent_count,
        COALESCE(r.r30d_sale_count, 0) AS r30d_sale_count,
        r.r30d_rent_median_base_per_sqm,
        r.r30d_rent_median_total_per_sqm,
        r.r30d_sale_median_per_sqm,
        CASE
            WHEN COALESCE(r.r30d_rent_count, 0) >= 3 AND COALESCE(r.r30d_sale_count, 0) >= 3
            THEN ROUND(100.0 * (r.r30d_rent_median_base_per_sqm * 12.0) / NULLIF(r.r30d_sale_median_per_sqm, 0), 2)
            ELSE NULL
        END AS r30d_gross_rental_yield_pct,
        CASE
            WHEN COALESCE(r.r30d_rent_count, 0) >= 3 AND COALESCE(r.r30d_sale_count, 0) >= 3
            THEN ROUND(r.r30d_sale_median_per_sqm / NULLIF(r.r30d_rent_median_base_per_sqm * 12.0, 0), 1)
            ELSE NULL
        END AS r30d_price_to_rent_years
    FROM r30d_hex_stats r
    FULL OUTER JOIN active_hex_stats a
      ON a.h3_resolution = r.h3_resolution
     AND a.h3_cell = r.h3_cell
     AND a.property_type = r.property_type
    CROSS JOIN latest_date ld
    LEFT JOIN {{ source('bronze', 'h3_cell_geometry') }} g
      ON g.h3_cell = COALESCE(a.h3_cell, r.h3_cell)
),
with_benchmarks AS (
    SELECT
        c.*,
        ROUND(
            MEDIAN(c.gross_rental_yield_pct) FILTER (
                WHERE c.has_reliable_sample_5 AND c.is_krakow_city
            )
            OVER (PARTITION BY c.h3_resolution, c.property_type),
            2
        ) AS krakow_benchmark_yield_pct
    FROM combined c
)
SELECT
    wb.*,
    ROUND(wb.gross_rental_yield_pct - wb.krakow_benchmark_yield_pct, 2) AS yield_vs_benchmark_pp,
    CASE
        WHEN NOT wb.has_min_sample_3 OR wb.gross_rental_yield_pct IS NULL THEN NULL
        WHEN wb.gross_rental_yield_pct >= 6.0 THEN 'Buy favors (Yield >= 6.0%)'
        WHEN wb.gross_rental_yield_pct >= 5.0 THEN 'Balanced (5.0% - 6.0%)'
        ELSE 'Rent favors (Yield < 5.0%)'
    END AS buy_vs_rent_signal
FROM with_benchmarks wb
