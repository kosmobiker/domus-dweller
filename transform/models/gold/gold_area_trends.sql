-- depends_on: {{ ref('int_listing_daily_state') }}
-- depends_on: {{ ref('listing_identity') }}
WITH area_base AS (
    SELECT
        snapshot_date,
        city,
        COALESCE(district, city) AS district,
        mode,
        property_type,
        source,
        source_listing_id,
        price_total,
        price_per_sqm,
        rent_total_monthly,
        rent_total_per_sqm,
        seller_segment,
        days_on_market,
        is_first_seen_day,
        price_changed_flag
    FROM {{ ref('int_listing_daily_state') }}
    WHERE city IS NOT NULL
),
clean_listing_areas AS (
    SELECT DISTINCT
        source,
        source_listing_id,
        mode,
        property_type,
        LAST_VALUE(city) OVER (
            PARTITION BY source, source_listing_id, mode
            ORDER BY snapshot_date
            ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
        ) AS city,
        LAST_VALUE(district) OVER (
            PARTITION BY source, source_listing_id, mode
            ORDER BY snapshot_date
            ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
        ) AS district
    FROM area_base
),
delisted_daily AS (
    SELECT
        CAST(COALESCE(i.delisted_at, i.last_seen_at) AS DATE) AS snapshot_date,
        la.city,
        la.district,
        i.mode,
        la.property_type,
        COUNT(*) AS delisted_listings
    FROM {{ ref('listing_identity') }} i
    JOIN clean_listing_areas la
      ON i.source = la.source
     AND i.source_listing_id = la.source_listing_id
     AND i.mode = la.mode
    WHERE i.is_active = FALSE
    GROUP BY 1, 2, 3, 4, 5
),
daily_agg AS (
    SELECT
        'daily' AS period_grain,
        a.snapshot_date AS period_date,
        a.city,
        a.district,
        (a.city = 'Kraków') AS is_krakow_city,
        a.mode,
        a.property_type,
        COUNT(*) AS active_listings,
        COUNT(*) FILTER (WHERE a.is_first_seen_day) AS new_listings,
        COALESCE(MAX(dl.delisted_listings), 0) AS delisted_listings,
        COUNT(*) FILTER (WHERE a.price_changed_flag) AS price_changed_listings,
        COUNT(*) FILTER (WHERE a.seller_segment = 'private') AS private_listings,
        COUNT(*) FILTER (WHERE a.seller_segment = 'professional') AS professional_listings,
        ROUND(100.0 * COUNT(*) FILTER (WHERE a.seller_segment = 'private') / NULLIF(COUNT(*), 0), 1) AS private_share_pct,
        ROUND(MEDIAN(a.days_on_market), 1) AS median_days_on_market,
        ROUND(MEDIAN(a.price_total), 0) AS median_price_total,
        ROUND(QUANTILE_CONT(a.price_total, 0.25), 0) AS p25_price_total,
        ROUND(QUANTILE_CONT(a.price_total, 0.75), 0) AS p75_price_total,
        ROUND(MEDIAN(a.price_per_sqm), 2) AS median_price_per_sqm,
        ROUND(QUANTILE_CONT(a.price_per_sqm, 0.25), 2) AS p25_price_per_sqm,
        ROUND(QUANTILE_CONT(a.price_per_sqm, 0.75), 2) AS p75_price_per_sqm,
        ROUND(MEDIAN(a.rent_total_monthly), 0) AS median_rent_total_monthly,
        ROUND(MEDIAN(a.rent_total_per_sqm), 2) AS median_rent_total_per_sqm
    FROM area_base a
    LEFT JOIN delisted_daily dl
      ON dl.snapshot_date = a.snapshot_date
     AND dl.city = a.city
     AND dl.district = a.district
     AND dl.mode = a.mode
     AND dl.property_type = a.property_type
    GROUP BY a.snapshot_date, a.city, a.district, a.mode, a.property_type
),
daily_with_rolling AS (
    SELECT
        d.*,
        ROUND(
            MEDIAN(d.median_price_per_sqm) OVER (
                PARTITION BY d.city, d.district, d.mode, d.property_type
                ORDER BY d.period_date
                RANGE BETWEEN INTERVAL '29 days' PRECEDING AND CURRENT ROW
            ),
            2
        ) AS rolling_30d_median_price_sqm,
        ROUND(
            MEDIAN(d.median_price_per_sqm) OVER (
                PARTITION BY d.city, d.district, d.mode, d.property_type
                ORDER BY d.period_date
                RANGE BETWEEN INTERVAL '89 days' PRECEDING AND CURRENT ROW
            ),
            2
        ) AS rolling_90d_median_price_sqm
    FROM daily_agg d
),
weekly_agg AS (
    SELECT
        'weekly' AS period_grain,
        CAST(DATE_TRUNC('week', a.snapshot_date) AS DATE) AS period_date,
        a.city,
        a.district,
        (a.city = 'Kraków') AS is_krakow_city,
        a.mode,
        a.property_type,
        COUNT(DISTINCT (a.source, a.source_listing_id)) AS active_listings,
        COUNT(*) FILTER (WHERE a.is_first_seen_day) AS new_listings,
        COALESCE(SUM(dl_w.delisted_listings), 0) AS delisted_listings,
        COUNT(*) FILTER (WHERE a.price_changed_flag) AS price_changed_listings,
        COUNT(DISTINCT (a.source, a.source_listing_id)) FILTER (WHERE a.seller_segment = 'private') AS private_listings,
        COUNT(DISTINCT (a.source, a.source_listing_id)) FILTER (WHERE a.seller_segment = 'professional') AS professional_listings,
        ROUND(
            100.0 * COUNT(DISTINCT (a.source, a.source_listing_id)) FILTER (WHERE a.seller_segment = 'private')
            / NULLIF(COUNT(DISTINCT (a.source, a.source_listing_id)), 0),
            1
        ) AS private_share_pct,
        ROUND(MEDIAN(a.days_on_market), 1) AS median_days_on_market,
        ROUND(MEDIAN(a.price_total), 0) AS median_price_total,
        ROUND(QUANTILE_CONT(a.price_total, 0.25), 0) AS p25_price_total,
        ROUND(QUANTILE_CONT(a.price_total, 0.75), 0) AS p75_price_total,
        ROUND(MEDIAN(a.price_per_sqm), 2) AS median_price_per_sqm,
        ROUND(QUANTILE_CONT(a.price_per_sqm, 0.25), 2) AS p25_price_per_sqm,
        ROUND(QUANTILE_CONT(a.price_per_sqm, 0.75), 2) AS p75_price_per_sqm,
        ROUND(MEDIAN(a.rent_total_monthly), 0) AS median_rent_total_monthly,
        ROUND(MEDIAN(a.rent_total_per_sqm), 2) AS median_rent_total_per_sqm,
        ROUND(MEDIAN(a.price_per_sqm), 2) AS rolling_30d_median_price_sqm,
        CAST(NULL AS DOUBLE) AS rolling_90d_median_price_sqm
    FROM area_base a
    LEFT JOIN (
        SELECT
            CAST(DATE_TRUNC('week', snapshot_date) AS DATE) AS week_date,
            city,
            district,
            mode,
            property_type,
            SUM(delisted_listings) AS delisted_listings
        FROM delisted_daily
        GROUP BY 1, 2, 3, 4, 5
    ) dl_w
      ON dl_w.week_date = CAST(DATE_TRUNC('week', a.snapshot_date) AS DATE)
     AND dl_w.city = a.city
     AND dl_w.district = a.district
     AND dl_w.mode = a.mode
     AND dl_w.property_type = a.property_type
    GROUP BY CAST(DATE_TRUNC('week', a.snapshot_date) AS DATE), a.city, a.district, a.mode, a.property_type
)
SELECT * FROM daily_with_rolling
UNION ALL
SELECT * FROM weekly_agg
