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
    SELECT
        source,
        source_listing_id,
        mode,
        property_type,
        city,
        district
    FROM area_base
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY source, source_listing_id, mode
        ORDER BY snapshot_date DESC
    ) = 1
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
daily_active_agg AS (
    SELECT
        snapshot_date AS period_date,
        city,
        district,
        mode,
        property_type,
        COUNT(*) AS active_listings,
        COUNT(*) FILTER (WHERE is_first_seen_day) AS new_listings,
        COUNT(*) FILTER (WHERE price_changed_flag) AS price_changed_listings,
        COUNT(*) FILTER (WHERE seller_segment = 'private') AS private_listings,
        COUNT(*) FILTER (WHERE seller_segment = 'professional') AS professional_listings,
        ROUND(100.0 * COUNT(*) FILTER (WHERE seller_segment = 'private') / NULLIF(COUNT(*), 0), 1) AS private_share_pct,
        ROUND(MEDIAN(days_on_market), 1) AS median_days_on_market,
        ROUND(MEDIAN(price_total), 0) AS median_price_total,
        ROUND(QUANTILE_CONT(price_total, 0.25), 0) AS p25_price_total,
        ROUND(QUANTILE_CONT(price_total, 0.75), 0) AS p75_price_total,
        ROUND(MEDIAN(price_per_sqm), 2) AS median_price_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.25), 2) AS p25_price_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.75), 2) AS p75_price_per_sqm,
        ROUND(MEDIAN(rent_total_monthly), 0) AS median_rent_total_monthly,
        ROUND(MEDIAN(rent_total_per_sqm), 2) AS median_rent_total_per_sqm
    FROM area_base
    GROUP BY snapshot_date, city, district, mode, property_type
),
daily_agg AS (
    SELECT
        'daily' AS period_grain,
        COALESCE(a.period_date, dl.snapshot_date) AS period_date,
        COALESCE(a.city, dl.city) AS city,
        COALESCE(a.district, dl.district) AS district,
        (COALESCE(a.city, dl.city) = 'Kraków') AS is_krakow_city,
        COALESCE(a.mode, dl.mode) AS mode,
        COALESCE(a.property_type, dl.property_type) AS property_type,
        COALESCE(a.active_listings, 0) AS active_listings,
        COALESCE(a.new_listings, 0) AS new_listings,
        COALESCE(dl.delisted_listings, 0) AS delisted_listings,
        COALESCE(a.price_changed_listings, 0) AS price_changed_listings,
        COALESCE(a.private_listings, 0) AS private_listings,
        COALESCE(a.professional_listings, 0) AS professional_listings,
        a.private_share_pct,
        a.median_days_on_market,
        a.median_price_total,
        a.p25_price_total,
        a.p75_price_total,
        a.median_price_per_sqm,
        a.p25_price_per_sqm,
        a.p75_price_per_sqm,
        a.median_rent_total_monthly,
        a.median_rent_total_per_sqm
    FROM daily_active_agg a
    FULL OUTER JOIN delisted_daily dl
      ON dl.snapshot_date = a.period_date
     AND dl.city = a.city
     AND dl.district = a.district
     AND dl.mode = a.mode
     AND dl.property_type = a.property_type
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
delisted_weekly AS (
    SELECT
        CAST(DATE_TRUNC('week', snapshot_date) AS DATE) AS week_date,
        city,
        district,
        mode,
        property_type,
        SUM(delisted_listings) AS delisted_listings
    FROM delisted_daily
    GROUP BY 1, 2, 3, 4, 5
),
weekly_active_agg AS (
    SELECT
        CAST(DATE_TRUNC('week', snapshot_date) AS DATE) AS period_date,
        city,
        district,
        mode,
        property_type,
        COUNT(DISTINCT (source, source_listing_id)) AS active_listings,
        COUNT(*) FILTER (WHERE is_first_seen_day) AS new_listings,
        COUNT(*) FILTER (WHERE price_changed_flag) AS price_changed_listings,
        COUNT(DISTINCT (source, source_listing_id)) FILTER (WHERE seller_segment = 'private') AS private_listings,
        COUNT(DISTINCT (source, source_listing_id)) FILTER (WHERE seller_segment = 'professional') AS professional_listings,
        ROUND(
            100.0 * COUNT(DISTINCT (source, source_listing_id)) FILTER (WHERE seller_segment = 'private')
            / NULLIF(COUNT(DISTINCT (source, source_listing_id)), 0),
            1
        ) AS private_share_pct,
        ROUND(MEDIAN(days_on_market), 1) AS median_days_on_market,
        ROUND(MEDIAN(price_total), 0) AS median_price_total,
        ROUND(QUANTILE_CONT(price_total, 0.25), 0) AS p25_price_total,
        ROUND(QUANTILE_CONT(price_total, 0.75), 0) AS p75_price_total,
        ROUND(MEDIAN(price_per_sqm), 2) AS median_price_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.25), 2) AS p25_price_per_sqm,
        ROUND(QUANTILE_CONT(price_per_sqm, 0.75), 2) AS p75_price_per_sqm,
        ROUND(MEDIAN(rent_total_monthly), 0) AS median_rent_total_monthly,
        ROUND(MEDIAN(rent_total_per_sqm), 2) AS median_rent_total_per_sqm
    FROM area_base
    GROUP BY CAST(DATE_TRUNC('week', snapshot_date) AS DATE), city, district, mode, property_type
),
weekly_agg AS (
    SELECT
        'weekly' AS period_grain,
        COALESCE(a.period_date, dl_w.week_date) AS period_date,
        COALESCE(a.city, dl_w.city) AS city,
        COALESCE(a.district, dl_w.district) AS district,
        (COALESCE(a.city, dl_w.city) = 'Kraków') AS is_krakow_city,
        COALESCE(a.mode, dl_w.mode) AS mode,
        COALESCE(a.property_type, dl_w.property_type) AS property_type,
        COALESCE(a.active_listings, 0) AS active_listings,
        COALESCE(a.new_listings, 0) AS new_listings,
        COALESCE(dl_w.delisted_listings, 0) AS delisted_listings,
        COALESCE(a.price_changed_listings, 0) AS price_changed_listings,
        COALESCE(a.private_listings, 0) AS private_listings,
        COALESCE(a.professional_listings, 0) AS professional_listings,
        a.private_share_pct,
        a.median_days_on_market,
        a.median_price_total,
        a.p25_price_total,
        a.p75_price_total,
        a.median_price_per_sqm,
        a.p25_price_per_sqm,
        a.p75_price_per_sqm,
        a.median_rent_total_monthly,
        a.median_rent_total_per_sqm
    FROM weekly_active_agg a
    FULL OUTER JOIN delisted_weekly dl_w
      ON dl_w.week_date = a.period_date
     AND dl_w.city = a.city
     AND dl_w.district = a.district
     AND dl_w.mode = a.mode
     AND dl_w.property_type = a.property_type
),
weekly_with_rolling AS (
    SELECT
        w.*,
        ROUND(
            MEDIAN(w.median_price_per_sqm) OVER (
                PARTITION BY w.city, w.district, w.mode, w.property_type
                ORDER BY w.period_date
                RANGE BETWEEN INTERVAL '28 days' PRECEDING AND CURRENT ROW
            ),
            2
        ) AS rolling_30d_median_price_sqm,
        ROUND(
            MEDIAN(w.median_price_per_sqm) OVER (
                PARTITION BY w.city, w.district, w.mode, w.property_type
                ORDER BY w.period_date
                RANGE BETWEEN INTERVAL '84 days' PRECEDING AND CURRENT ROW
            ),
            2
        ) AS rolling_90d_median_price_sqm
    FROM weekly_agg w
)
SELECT * FROM daily_with_rolling
UNION ALL
SELECT * FROM weekly_with_rolling
