-- depends_on: {{ ref('listing_versions') }}
-- depends_on: {{ ref('listing_identity') }}
-- Gold-layer residential hygiene and daily state reconstruction.
-- Keeps Bronze and Silver raw while enforcing Gold-only filters:
--   1. Residential only: property_type IN ('flat', 'house'); excludes 'room' (pokoje) & commercial titles
--   2. Krakow corridor bounds for geocoded rows or explicit Krakow metro cities
--   3. Reasonable residential area, price, price/sqm, and rent_additional bounds
WITH spine_bounds AS (
    SELECT
        GREATEST(
            MIN(CAST(first_seen_at AS DATE)),
            CAST(MAX(last_seen_at) AS DATE) - INTERVAL '180 days'
        ) AS min_date,
        CAST(MAX(last_seen_at) AS DATE) AS max_active_date
    FROM {{ ref('listing_identity') }}
),
mode_bounds AS (
    SELECT
        mode,
        CAST(MAX(last_seen_at) AS DATE) AS mode_max_active_date
    FROM {{ ref('listing_identity') }}
    GROUP BY mode
),
date_spine AS (
    SELECT CAST(r.dt AS DATE) AS snapshot_date
    FROM spine_bounds s
    CROSS JOIN RANGE(
        s.min_date,
        CAST(s.max_active_date + INTERVAL '1 day' AS DATE),
        INTERVAL '1 day'
    ) AS r(dt)
    WHERE s.min_date IS NOT NULL AND s.max_active_date IS NOT NULL
),
latest_urls AS (
    SELECT
        source,
        source_listing_id,
        mode,
        source_url
    FROM (
        SELECT source, source_listing_id, mode, source_url, snapshot_date, ingested_at
        FROM {{ source('bronze', 'rent_bronze') }}
        UNION ALL
        SELECT source, source_listing_id, mode, source_url, snapshot_date, ingested_at
        FROM {{ source('bronze', 'sale_bronze') }}
    ) all_bronze
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY source, source_listing_id, mode
        ORDER BY snapshot_date DESC, ingested_at DESC
    ) = 1
),
normalized_versions AS (
    SELECT
        v.*,
        COALESCE(
            NULLIF(TRIM(v.property_type), ''),
            {{ infer_property_type_from_title("v.title", "v.mode") }}
        ) AS eff_property_type,
        LEAST(
            CAST(v.dbt_valid_from AS DATE),
            COALESCE(CAST(v.ingested_at AS DATE), CAST(v.dbt_valid_from AS DATE))
        ) AS eff_from_date
    FROM {{ ref('listing_versions') }} v
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY v.source, v.source_listing_id, v.mode, eff_from_date
        ORDER BY v.dbt_valid_from DESC, (v.dbt_valid_to IS NULL) DESC, v.dbt_updated_at DESC
    ) = 1
),
version_spans AS (
    SELECT
        nv.source,
        nv.source_listing_id,
        nv.mode,
        nv.eff_property_type AS property_type,
        nv.title,
        nv.price_total,
        COALESCE(
            NULLIF(nv.price_per_sqm, 0),
            ROUND(nv.price_total / NULLIF(nv.area_sqm, 0), 2)
        ) AS eff_price_per_sqm,
        nv.currency,
        CASE
            WHEN nv.mode = 'rent'
             AND nv.rent_additional BETWEEN 0 AND 5000
             AND nv.rent_additional <= nv.price_total * 2
            THEN nv.rent_additional
            ELSE NULL
        END AS rent_additional_clean,
        nv.rent_additional_currency,
        nv.area_sqm,
        nv.rooms,
        nv.floor,
        nv.building_type,
        nv.market_type,
        nv.seller_segment,
        nv.seller_name,
        nv.city,
        nv.district,
        nv.location_approx,
        nv.latitude,
        nv.longitude,
        GREATEST(nv.eff_from_date, CAST(i.first_seen_at AS DATE)) AS span_start,
        CAST(
            COALESCE(
                LEAD(nv.eff_from_date) OVER (
                    PARTITION BY nv.source, nv.source_listing_id, nv.mode
                    ORDER BY nv.eff_from_date ASC, nv.dbt_valid_from ASC
                ) - INTERVAL '1 day',
                CASE
                    WHEN i.is_active THEN mb.mode_max_active_date
                    ELSE CAST(i.last_seen_at AS DATE)
                END
            ) AS DATE
        ) AS span_end,
        i.first_seen_at,
        i.last_seen_at,
        i.is_active,
        i.delisted_at,
        mb.mode_max_active_date AS max_active_date,
        u.source_url,
        h3.h3_cell_res8,
        h3.h3_cell_res9
    FROM normalized_versions nv
    JOIN {{ ref('listing_identity') }} i
      ON nv.source = i.source
     AND nv.source_listing_id = i.source_listing_id
     AND nv.mode = i.mode
    JOIN mode_bounds mb
      ON nv.mode = mb.mode
    LEFT JOIN latest_urls u
      ON nv.source = u.source
     AND nv.source_listing_id = u.source_listing_id
     AND nv.mode = u.mode
    LEFT JOIN {{ source('bronze', 'coord_h3_index') }} h3
      ON nv.latitude IS NOT NULL
     AND nv.longitude IS NOT NULL
     AND h3.coord_key = printf(
         '%.6f,%.6f',
         CASE WHEN ROUND(CAST(nv.latitude AS DOUBLE), 6) = -0.0 THEN 0.0 ELSE ROUND(CAST(nv.latitude AS DOUBLE), 6) END,
         CASE WHEN ROUND(CAST(nv.longitude AS DOUBLE), 6) = -0.0 THEN 0.0 ELSE ROUND(CAST(nv.longitude AS DOUBLE), 6) END
     )
    WHERE nv.eff_property_type IN ('flat', 'house')
      -- Exclude commercial, non-residential, and special legal-form (TBS/life-estate/fractional-share) listings in Gold
      AND NOT REGEXP_MATCHES(
          LOWER(COALESCE(nv.title, '')),
          '(lokal (u[zż]ytkow|us[łl]ugow|handlow|biurow|gastronom|niemieszkaln)|niemieszkaln|pod dzia[łl]alno|powierzchni[aę] biurow|biuro na wynajem|hala (produkcyjn|magazynow)|obiekt handlowy|wynajem kr[oó]tkoterminow|na doby|\btbs\b|partycypacj|do[zż]ywoci|udzia[łl] w )'
      )
      AND NOT (
          COALESCE(nv.area_sqm, 0) < 20
          AND REGEXP_MATCHES(
              LOWER(COALESCE(nv.title, '')),
              '(gara[zż] (do wynaj|na wynaj)|miejsc[ae] (parkingow|postojow))'
          )
      )
      -- Krakow corridor geo guard (drops Opole/Kędzierzyn/Wodzisław spillover while keeping Krakow + 30km ring)
      AND (
          (nv.latitude BETWEEN 49.75 AND 50.35 AND nv.longitude BETWEEN 19.45 AND 20.45)
          OR (
              (nv.latitude IS NULL OR nv.longitude IS NULL)
              AND nv.city IN ('Kraków', 'Wieliczka', 'Skawina', 'Niepołomice', 'Zabierzów', 'Zielonki', 'Świątniki Górne')
          )
      )
      -- Gold-only residential bounds
      AND (
          (nv.eff_property_type = 'flat' AND nv.area_sqm BETWEEN 12 AND 250)
          OR (nv.eff_property_type = 'house' AND nv.area_sqm BETWEEN 35 AND 500)
      )
      AND (nv.rooms IS NULL OR nv.rooms BETWEEN 1 AND 15)
),
filtered_spans AS (
    SELECT *
    FROM version_spans
    WHERE (
        (mode = 'rent' AND price_total BETWEEN 700 AND 30000 AND eff_price_per_sqm BETWEEN 20 AND 350)
        OR (mode = 'sale' AND price_total BETWEEN 120000 AND 12000000 AND eff_price_per_sqm BETWEEN 3500 AND 45000)
    )
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY source, source_listing_id, mode, span_start
        ORDER BY span_end DESC
    ) = 1
),
daily_expanded AS (
    SELECT
        d.snapshot_date,
        fs.source,
        fs.source_listing_id,
        fs.mode,
        fs.property_type,
        fs.title,
        fs.source_url,
        fs.price_total,
        fs.eff_price_per_sqm AS price_per_sqm,
        fs.currency,
        fs.rent_additional_clean,
        fs.rent_additional_currency,
        CASE
            WHEN fs.mode = 'rent' THEN fs.price_total + COALESCE(fs.rent_additional_clean, 0)
            ELSE NULL
        END AS rent_total_monthly,
        CASE
            WHEN fs.mode = 'rent' THEN ROUND((fs.price_total + COALESCE(fs.rent_additional_clean, 0)) / NULLIF(fs.area_sqm, 0), 2)
            ELSE NULL
        END AS rent_total_per_sqm,
        fs.area_sqm,
        fs.rooms,
        fs.floor,
        fs.building_type,
        fs.market_type,
        fs.seller_segment,
        fs.seller_name,
        fs.city,
        fs.district,
        fs.location_approx,
        fs.latitude,
        fs.longitude,
        fs.h3_cell_res8,
        fs.h3_cell_res9,
        fs.first_seen_at,
        fs.last_seen_at,
        fs.is_active,
        fs.delisted_at,
        (d.snapshot_date = fs.max_active_date AND fs.is_active) AS is_latest_snapshot,
        (d.snapshot_date = CAST(fs.first_seen_at AS DATE)) AS is_first_seen_day,
        GREATEST(0, DATE_DIFF('day', CAST(fs.first_seen_at AS DATE), d.snapshot_date)) AS days_on_market
    FROM filtered_spans fs
    JOIN date_spine d
      ON d.snapshot_date BETWEEN fs.span_start AND fs.span_end
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY d.snapshot_date, fs.source, fs.source_listing_id, fs.mode
        ORDER BY fs.span_start DESC
    ) = 1
)
SELECT
    de.*,
    LAG(de.price_total) OVER (
        PARTITION BY de.source, de.source_listing_id, de.mode
        ORDER BY de.snapshot_date
    ) AS prev_day_price_total,
    COALESCE(
        de.price_total != LAG(de.price_total) OVER (
            PARTITION BY de.source, de.source_listing_id, de.mode
            ORDER BY de.snapshot_date
        ),
        FALSE
    ) AS price_changed_flag,
    ROUND(
        100.0 * (
            de.price_total - LAG(de.price_total) OVER (
                PARTITION BY de.source, de.source_listing_id, de.mode
                ORDER BY de.snapshot_date
            )
        ) / NULLIF(
            LAG(de.price_total) OVER (
                PARTITION BY de.source, de.source_listing_id, de.mode
                ORDER BY de.snapshot_date
            ),
            0
        ),
        2
    ) AS price_change_pct
FROM daily_expanded de
