-- depends_on: {{ ref('int_listing_daily_state') }}
WITH h3_daily_points AS (
    SELECT snapshot_date, 8 AS h3_resolution, h3_cell_res8 AS h3_cell, mode, property_type,
           source, source_listing_id, price_total, price_per_sqm,
           rent_additional_clean, rent_total_monthly, rent_total_per_sqm,
           seller_segment, days_on_market, is_first_seen_day, price_changed_flag
    FROM {{ ref('int_listing_daily_state') }}
    WHERE h3_cell_res8 IS NOT NULL
    UNION ALL
    SELECT snapshot_date, 9 AS h3_resolution, h3_cell_res9 AS h3_cell, mode, property_type,
           source, source_listing_id, price_total, price_per_sqm,
           rent_additional_clean, rent_total_monthly, rent_total_per_sqm,
           seller_segment, days_on_market, is_first_seen_day, price_changed_flag
    FROM {{ ref('int_listing_daily_state') }}
    WHERE h3_cell_res9 IS NOT NULL
),
daily_agg AS (
    SELECT
        snapshot_date,
        h3_resolution,
        h3_cell,
        mode,
        property_type,
        COUNT(*) AS active_listings,
        COUNT(*) FILTER (WHERE is_first_seen_day) AS new_listings,
        COUNT(*) FILTER (WHERE price_changed_flag) AS price_changed_listings,
        ROUND(100.0 * COUNT(*) FILTER (WHERE seller_segment = 'private') / NULLIF(COUNT(*), 0), 1) AS private_share_pct,
        ROUND(100.0 * COUNT(*) FILTER (WHERE seller_segment = 'professional') / NULLIF(COUNT(*), 0), 1) AS professional_share_pct,
        ROUND(MEDIAN(days_on_market), 1) AS median_days_on_market,
        ROUND(MEDIAN(price_total), 0) AS median_price_total,
        ROUND(QUANTILE_CONT(price_total, 0.25), 0) AS p25_price_total,
        ROUND(QUANTILE_CONT(price_total, 0.75), 0) AS p75_price_total,
        ROUND(MEDIAN(price_per_sqm), 2) AS median_price_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.25), 2) AS p25_price_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.75), 2) AS p75_price_per_sqm,
        ROUND(MEDIAN(rent_total_monthly), 0) AS median_rent_total_monthly,
        ROUND(MEDIAN(rent_total_per_sqm), 2) AS median_rent_total_per_sqm,
        ROUND(100.0 * COUNT(*) FILTER (WHERE rent_additional_clean IS NOT NULL) / NULLIF(COUNT(*), 0), 1) AS rent_additional_coverage_pct
    FROM h3_daily_points
    GROUP BY snapshot_date, h3_resolution, h3_cell, mode, property_type
)
SELECT
    d.*,
    g.center_lat,
    g.center_lon,
    g.polygon_lonlat_json,
    COUNT(*) OVER (
        PARTITION BY d.h3_resolution, d.h3_cell, d.mode, d.property_type
        ORDER BY d.snapshot_date
        RANGE BETWEEN INTERVAL '29 days' PRECEDING AND CURRENT ROW
    ) AS rolling_30d_days_observed,
    ROUND(
        MEDIAN(d.median_price_per_sqm) OVER (
            PARTITION BY d.h3_resolution, d.h3_cell, d.mode, d.property_type
            ORDER BY d.snapshot_date
            RANGE BETWEEN INTERVAL '29 days' PRECEDING AND CURRENT ROW
        ),
        2
    ) AS rolling_30d_median_price_sqm,
    ROUND(
        MEDIAN(d.median_rent_total_per_sqm) OVER (
            PARTITION BY d.h3_resolution, d.h3_cell, d.mode, d.property_type
            ORDER BY d.snapshot_date
            RANGE BETWEEN INTERVAL '29 days' PRECEDING AND CURRENT ROW
        ),
        2
    ) AS rolling_30d_median_rent_total_sqm,
    ROUND(
        MEDIAN(d.median_price_per_sqm) OVER (
            PARTITION BY d.h3_resolution, d.h3_cell, d.mode, d.property_type
            ORDER BY d.snapshot_date
            RANGE BETWEEN INTERVAL '89 days' PRECEDING AND CURRENT ROW
        ),
        2
    ) AS rolling_90d_median_price_sqm,
    ROUND(
        MEDIAN(d.median_rent_total_per_sqm) OVER (
            PARTITION BY d.h3_resolution, d.h3_cell, d.mode, d.property_type
            ORDER BY d.snapshot_date
            RANGE BETWEEN INTERVAL '89 days' PRECEDING AND CURRENT ROW
        ),
        2
    ) AS rolling_90d_median_rent_total_sqm
FROM daily_agg d
LEFT JOIN {{ source('bronze', 'h3_cell_geometry') }} g
  ON g.h3_cell = d.h3_cell
