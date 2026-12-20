-- depends_on: {{ ref('int_listing_daily_state') }}
-- depends_on: {{ ref('krakow_buy_vs_rent_h3') }}
-- depends_on: {{ ref('krakow_buy_vs_rent_district') }}
WITH price_change_history AS (
    SELECT
        source,
        source_listing_id,
        mode,
        COUNT(*) FILTER (WHERE price_changed_flag) AS price_changes_count
    FROM {{ ref('int_listing_daily_state') }}
    GROUP BY source, source_listing_id, mode
),
active_listings AS (
    SELECT *
    FROM {{ ref('int_listing_daily_state') }}
    WHERE is_latest_snapshot
)
SELECT
    l.source,
    l.source_listing_id,
    l.mode,
    l.property_type,
    l.title,
    l.source_url,
    l.city,
    l.district,
    (l.city = 'Kraków') AS is_krakow_city,
    l.latitude,
    l.longitude,
    l.h3_cell_res8,
    l.h3_cell_res9,
    l.price_total,
    l.price_per_sqm,
    l.rent_additional_clean AS rent_additional,
    l.rent_total_monthly,
    l.rent_total_per_sqm,
    l.area_sqm,
    l.rooms,
    l.floor,
    l.building_type,
    l.market_type,
    l.seller_segment,
    l.seller_name,
    CAST(l.first_seen_at AS DATE) AS first_seen_date,
    l.days_on_market,
    COALESCE(pch.price_changes_count, 0) AS price_changes_count,
    CASE
        WHEN l.mode = 'sale' AND h3b.sale_listing_count >= 5 THEN h3b.sale_median_per_sqm
        WHEN l.mode = 'sale' AND db.sale_listing_count >= 3 THEN db.sale_median_per_sqm
        WHEN l.mode = 'rent' AND h3b.rent_listing_count >= 5 THEN h3b.rent_median_base_per_sqm
        WHEN l.mode = 'rent' AND db.rent_listing_count >= 3 THEN db.rent_median_base_per_sqm
        ELSE NULL
    END AS local_benchmark_price_sqm,
    CASE
        WHEN (l.mode = 'sale' AND h3b.sale_listing_count >= 5)
          OR (l.mode = 'rent' AND h3b.rent_listing_count >= 5) THEN 'h3_res8'
        WHEN (l.mode = 'sale' AND db.sale_listing_count >= 3)
          OR (l.mode = 'rent' AND db.rent_listing_count >= 3) THEN 'district'
        ELSE NULL
    END AS benchmark_scope,
    ROUND(
        100.0 * (
            l.price_per_sqm - CASE
                WHEN l.mode = 'sale' AND h3b.sale_listing_count >= 5 THEN h3b.sale_median_per_sqm
                WHEN l.mode = 'sale' AND db.sale_listing_count >= 3 THEN db.sale_median_per_sqm
                WHEN l.mode = 'rent' AND h3b.rent_listing_count >= 5 THEN h3b.rent_median_base_per_sqm
                WHEN l.mode = 'rent' AND db.rent_listing_count >= 3 THEN db.rent_median_base_per_sqm
                ELSE NULL
            END
        ) / NULLIF(
            CASE
                WHEN l.mode = 'sale' AND h3b.sale_listing_count >= 5 THEN h3b.sale_median_per_sqm
                WHEN l.mode = 'sale' AND db.sale_listing_count >= 3 THEN db.sale_median_per_sqm
                WHEN l.mode = 'rent' AND h3b.rent_listing_count >= 5 THEN h3b.rent_median_base_per_sqm
                WHEN l.mode = 'rent' AND db.rent_listing_count >= 3 THEN db.rent_median_base_per_sqm
                ELSE NULL
            END,
            0
        ),
        1
    ) AS price_vs_benchmark_pct,
    COALESCE(
        CASE WHEN h3b.rent_listing_count >= 3 THEN h3b.rent_median_base_per_sqm ELSE NULL END,
        CASE WHEN db.rent_listing_count >= 3 THEN db.rent_median_base_per_sqm ELSE NULL END
    ) AS local_rent_benchmark_base_sqm,
    CASE
        WHEN l.mode = 'sale' THEN ROUND(
            l.area_sqm * COALESCE(
                CASE WHEN h3b.rent_listing_count >= 3 THEN h3b.rent_median_base_per_sqm ELSE NULL END,
                CASE WHEN db.rent_listing_count >= 3 THEN db.rent_median_base_per_sqm ELSE NULL END
            ),
            0
        )
        ELSE NULL
    END AS estimated_monthly_base_rent,
    CASE
        WHEN l.mode = 'sale' THEN ROUND(
            100.0 * (
                12.0 * COALESCE(
                    CASE WHEN h3b.rent_listing_count >= 3 THEN h3b.rent_median_base_per_sqm ELSE NULL END,
                    CASE WHEN db.rent_listing_count >= 3 THEN db.rent_median_base_per_sqm ELSE NULL END
                )
            ) / NULLIF(l.price_per_sqm, 0),
            2
        )
        ELSE NULL
    END AS estimated_listing_gross_yield_pct,
    CASE
        WHEN l.mode = 'sale' THEN ROUND(
            l.price_per_sqm / NULLIF(
                12.0 * COALESCE(
                    CASE WHEN h3b.rent_listing_count >= 3 THEN h3b.rent_median_base_per_sqm ELSE NULL END,
                    CASE WHEN db.rent_listing_count >= 3 THEN db.rent_median_base_per_sqm ELSE NULL END
                ),
                0
            ),
            1
        )
        ELSE NULL
    END AS estimated_price_to_rent_years
FROM active_listings l
LEFT JOIN price_change_history pch
  ON pch.source = l.source
 AND pch.source_listing_id = l.source_listing_id
 AND pch.mode = l.mode
LEFT JOIN {{ ref('krakow_buy_vs_rent_h3') }} h3b
  ON h3b.h3_resolution = 8
 AND h3b.h3_cell = l.h3_cell_res8
 AND h3b.property_type = l.property_type
LEFT JOIN {{ ref('krakow_buy_vs_rent_district') }} db
  ON db.city = l.city
 AND db.district = COALESCE(l.district, l.city)
 AND db.property_type = l.property_type
