-- depends_on: {{ ref('int_listing_daily_state') }}
-- depends_on: {{ ref('listing_identity') }}
WITH latest_date AS (
    SELECT MAX(snapshot_date) AS max_date
    FROM {{ ref('int_listing_daily_state') }}
    WHERE is_latest_snapshot
),
active_district_stats AS (
    SELECT
        city,
        COALESCE(district, city) AS district,
        property_type,
        MAX(snapshot_date) AS snapshot_date,
        (city = 'Kraków') AS is_krakow_city,
        ROUND(AVG(latitude), 6) AS avg_lat,
        ROUND(AVG(longitude), 6) AS avg_lon,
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
        ) AS sale_primary_market_share_pct,
        ROUND(
            100.0 * COUNT(*) FILTER (WHERE seller_segment = 'private')
            / NULLIF(COUNT(*), 0),
            1
        ) AS private_seller_share_pct
    FROM {{ ref('int_listing_daily_state') }}
    WHERE is_latest_snapshot
      AND city IS NOT NULL
    GROUP BY city, COALESCE(district, city), property_type
),
activity_30d AS (
    SELECT
        city,
        COALESCE(district, city) AS district,
        property_type,
        COUNT(*) FILTER (WHERE is_first_seen_day) AS new_listings_30d,
        COUNT(*) FILTER (WHERE price_changed_flag) AS price_changed_30d
    FROM {{ ref('int_listing_daily_state') }} s
    CROSS JOIN latest_date ld
    WHERE s.snapshot_date BETWEEN CAST(ld.max_date - INTERVAL '29 days' AS DATE) AND ld.max_date
      AND s.city IS NOT NULL
    GROUP BY city, COALESCE(district, city), property_type
)
SELECT
    d.city,
    d.district,
    d.property_type,
    d.snapshot_date,
    d.is_krakow_city,
    d.avg_lat,
    d.avg_lon,
    d.rent_listing_count,
    d.sale_listing_count,
    LEAST(d.rent_listing_count, d.sale_listing_count) AS min_side_sample_count,
    (d.rent_listing_count >= 5 AND d.sale_listing_count >= 5) AS has_reliable_sample_5,
    d.rent_median_price_total,
    d.rent_median_base_per_sqm,
    d.rent_p25_base_per_sqm,
    d.rent_p75_base_per_sqm,
    d.rent_median_additional,
    d.rent_median_total_monthly,
    d.rent_median_total_per_sqm,
    d.rent_median_area_sqm,
    d.rent_median_dom_days,
    d.sale_median_price_total,
    d.sale_median_per_sqm,
    d.sale_p25_per_sqm,
    d.sale_p75_per_sqm,
    d.sale_median_area_sqm,
    d.sale_median_dom_days,
    d.sale_primary_market_share_pct,
    d.private_seller_share_pct,
    COALESCE(a.new_listings_30d, 0) AS new_listings_30d,
    COALESCE(a.price_changed_30d, 0) AS price_changed_30d,
    CASE
        WHEN d.rent_listing_count >= 3 AND d.sale_listing_count >= 3
        THEN ROUND(100.0 * (d.rent_median_base_per_sqm * 12.0) / NULLIF(d.sale_median_per_sqm, 0), 2)
        ELSE NULL
    END AS gross_rental_yield_pct,
    CASE
        WHEN d.rent_listing_count >= 3 AND d.sale_listing_count >= 3
        THEN ROUND(d.sale_median_per_sqm / NULLIF(d.rent_median_base_per_sqm * 12.0, 0), 1)
        ELSE NULL
    END AS price_to_rent_years,
    CASE
        WHEN d.rent_listing_count >= 3 AND d.sale_listing_count >= 3
        THEN ROUND(100.0 * (d.rent_median_total_per_sqm * 12.0) / NULLIF(d.sale_median_per_sqm, 0), 2)
        ELSE NULL
    END AS total_rent_to_sale_ratio_pct,
    CASE
        WHEN NOT (d.rent_listing_count >= 3 AND d.sale_listing_count >= 3) THEN NULL
        WHEN NULLIF(d.sale_median_per_sqm, 0) IS NULL OR d.rent_median_base_per_sqm IS NULL THEN NULL
        WHEN ROUND(100.0 * (d.rent_median_base_per_sqm * 12.0) / NULLIF(d.sale_median_per_sqm, 0), 2) >= 6.0
        THEN 'Buy favors (Yield >= 6.0%)'
        WHEN ROUND(100.0 * (d.rent_median_base_per_sqm * 12.0) / NULLIF(d.sale_median_per_sqm, 0), 2) >= 5.0
        THEN 'Balanced (5.0% - 6.0%)'
        ELSE 'Rent favors (Yield < 5.0%)'
    END AS buy_vs_rent_signal
FROM active_district_stats d
LEFT JOIN activity_30d a
  ON a.city = d.city
 AND a.district = d.district
 AND a.property_type = d.property_type
