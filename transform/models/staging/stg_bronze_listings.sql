WITH rent_daily AS (
    SELECT
        snapshot_date,
        COUNT(DISTINCT (source, source_listing_id)) as daily_count
    FROM {{ source('bronze', 'rent_bronze') }}
    GROUP BY snapshot_date
),
rent_baseline AS (
    SELECT
        snapshot_date,
        daily_count,
        COUNT(*) OVER (
            ORDER BY snapshot_date ASC
            ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING
        ) as prior_days,
        MEDIAN(daily_count) OVER (
            ORDER BY snapshot_date ASC
            ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING
        ) as trailing_7d_median
    FROM rent_daily
),
rent_health AS (
    SELECT
        snapshot_date,
        (prior_days < 3) OR (daily_count >= 0.6 * trailing_7d_median) as is_healthy
    FROM rent_baseline
),
latest_rent AS (
    SELECT
        COALESCE(
            MAX(CASE WHEN is_healthy THEN snapshot_date END),
            MAX(snapshot_date)
        ) as max_date
    FROM rent_health
),
sale_daily AS (
    SELECT
        snapshot_date,
        COUNT(DISTINCT (source, source_listing_id)) as daily_count
    FROM {{ source('bronze', 'sale_bronze') }}
    GROUP BY snapshot_date
),
sale_baseline AS (
    SELECT
        snapshot_date,
        daily_count,
        COUNT(*) OVER (
            ORDER BY snapshot_date ASC
            ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING
        ) as prior_days,
        MEDIAN(daily_count) OVER (
            ORDER BY snapshot_date ASC
            ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING
        ) as trailing_7d_median
    FROM sale_daily
),
sale_health AS (
    SELECT
        snapshot_date,
        (prior_days < 3) OR (daily_count >= 0.6 * trailing_7d_median) as is_healthy
    FROM sale_baseline
),
latest_sale AS (
    SELECT
        COALESCE(
            MAX(CASE WHEN is_healthy THEN snapshot_date END),
            MAX(snapshot_date)
        ) as max_date
    FROM sale_health
),
rent_raw AS (
    SELECT 
        source,
        source_listing_id,
        mode,
        snapshot_date,
        ingested_at,
        payload_hash,
        TRY_CAST(raw_json AS JSON) as j
    FROM {{ source('bronze', 'rent_bronze') }}
    WHERE snapshot_date = (SELECT max_date FROM latest_rent)
),
sale_raw AS (
    SELECT 
        source,
        source_listing_id,
        mode,
        snapshot_date,
        ingested_at,
        payload_hash,
        TRY_CAST(raw_json AS JSON) as j
    FROM {{ source('bronze', 'sale_bronze') }}
    WHERE snapshot_date = (SELECT max_date FROM latest_sale)
),
combined_raw AS (
    SELECT * FROM rent_raw
    UNION ALL
    SELECT * FROM sale_raw
),
latest_details AS (
    SELECT 
        source,
        source_listing_id,
        mode,
        detail_json::JSON as dj
    FROM {{ source('bronze', 'listing_details') }}
    WHERE fetch_status = 'ok'
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY source, source_listing_id, mode 
        ORDER BY fetched_at DESC
    ) = 1
),
joined_raw AS (
    SELECT
        c.source,
        c.source_listing_id,
        c.mode,
        c.snapshot_date,
        c.ingested_at,
        c.payload_hash,
        c.j,
        COALESCE(d_exact.dj, d_null.dj) as dj
    FROM combined_raw c
    LEFT JOIN latest_details d_exact
        ON c.source = d_exact.source
        AND c.source_listing_id = d_exact.source_listing_id
        AND c.mode = d_exact.mode
    LEFT JOIN latest_details d_null
        ON c.source = d_null.source
        AND c.source_listing_id = d_null.source_listing_id
        AND d_null.mode IS NULL
),
extracted AS (
    SELECT
        source,
        source_listing_id,
        mode,
        snapshot_date,
        ingested_at,
        payload_hash,
        COALESCE(
            CASE
                WHEN lower(trim(dj->>'property_type')) IN ('flat', 'house', 'room')
                THEN lower(trim(dj->>'property_type'))
                ELSE NULL
            END,
            CASE
                WHEN lower(trim(j->>'property_type')) IN ('flat', 'house', 'room')
                THEN lower(trim(j->>'property_type'))
                ELSE NULL
            END,
            CASE
                WHEN COALESCE(
                    NULLIF(lower(trim(dj->>'property_type_source')), ''),
                    NULLIF(lower(trim(j->>'property_type_source')), '')
                ) = 'mieszkania' THEN 'flat'
                WHEN COALESCE(
                    NULLIF(lower(trim(dj->>'property_type_source')), ''),
                    NULLIF(lower(trim(j->>'property_type_source')), '')
                ) = 'domy' THEN 'house'
                WHEN COALESCE(
                    NULLIF(lower(trim(dj->>'property_type_source')), ''),
                    NULLIF(lower(trim(j->>'property_type_source')), '')
                ) = 'pokoje' THEN 'room'
                WHEN regexp_matches(
                    lower(COALESCE(j->>'title', dj->>'title', '')),
                    '(?:^|[^a-ząćęłńóśźż])(mieszkani[a-ząćęłńóśźż]*|kawalerk[a-ząćęłńóśźż]*|kawalerce|apartament[a-ząćęłńóśźż]*|garsonier[a-ząćęłńóśźż]*)(?:$|[^a-ząćęłńóśźż])'
                ) THEN 'flat'
                WHEN regexp_matches(
                    lower(COALESCE(j->>'title', dj->>'title', '')),
                    '(?:^|[^a-ząćęłńóśźż])(dom(?:u|em|y|ek|ku|kiem)?|bli[zź]niak[a-ząćęłńóśźż]*|szeregow(?:iec|c[a-ząćęłńóśźż]*|[oó]wk[a-ząćęłńóśźż]*))(?:$|[^a-ząćęłńóśźż])'
                ) THEN 'house'
                WHEN mode = 'rent'
                 AND regexp_matches(
                    lower(COALESCE(j->>'title', dj->>'title', '')),
                    '(?:^|[^a-ząćęłńóśźż])(pok[oó]j|pokoju|stancj[aąeęi])(?:$|[^a-ząćęłńóśźż])'
                ) THEN 'room'
                ELSE 'unknown'
            END
        ) as property_type,
        j->>'title' as title,
        TRY_CAST(j->>'price_total' AS DOUBLE) as price_total,
        COALESCE(TRY_CAST(dj->>'price_per_sqm_source' AS DOUBLE), TRY_CAST(j->>'price_per_sqm_source' AS DOUBLE)) as price_per_sqm_source,
        NULLIF(TRIM(j->>'currency'), '') as currency,
        COALESCE(TRY_CAST(dj->>'rent_additional' AS DOUBLE), TRY_CAST(j->>'rent_additional' AS DOUBLE)) as rent_additional,
        COALESCE(NULLIF(TRIM(dj->>'rent_additional_currency'), ''), NULLIF(TRIM(j->>'rent_additional_currency'), '')) as rent_additional_currency,
        COALESCE(NULLIF(TRIM(dj->>'building_type'), ''), NULLIF(TRIM(j->>'building_type'), '')) as building_type,
        COALESCE(NULLIF(TRIM(dj->>'market_type'), ''), NULLIF(TRIM(j->>'market_type'), '')) as market_type,
        COALESCE(NULLIF(TRIM(dj->>'seller_name'), ''), NULLIF(TRIM(j->>'seller_name'), '')) as seller_name,
        COALESCE(TRY_CAST(dj->>'area_sqm' AS DOUBLE), TRY_CAST(j->>'area_sqm' AS DOUBLE)) as area_sqm,
        COALESCE(TRY_CAST(dj->>'rooms' AS DOUBLE), TRY_CAST(j->>'rooms' AS DOUBLE)) as rooms,
        COALESCE(NULLIF(TRIM(dj->>'floor'), ''), NULLIF(TRIM(j->>'floor'), '')) as floor,
        COALESCE(
            CASE
                WHEN lower(trim(dj->>'seller_segment')) IN ('private', 'professional')
                THEN lower(trim(dj->>'seller_segment'))
                ELSE NULL
            END,
            CASE
                WHEN lower(trim(j->>'seller_segment')) IN ('private', 'professional')
                THEN lower(trim(j->>'seller_segment'))
                ELSE NULL
            END,
            'unknown'
        ) as seller_segment,
        COALESCE(NULLIF(TRIM(dj->>'city'), ''), NULLIF(TRIM(j->>'city'), '')) as json_city,
        COALESCE(NULLIF(TRIM(dj->>'municipality'), ''), NULLIF(TRIM(j->>'municipality'), '')) as json_municipality,
        COALESCE(
            NULLIF(NULLIF(TRIM(dj->>'district'), ''), 'Kraków'),
            NULLIF(NULLIF(TRIM(j->>'district'), ''), 'Kraków')
        ) as raw_district,
        COALESCE(NULLIF(TRIM(dj->>'location_approx'), ''), NULLIF(TRIM(j->>'location_approx'), '')) as raw_location_approx,
        TRY_CAST(dj->>'latitude' AS DOUBLE) as detail_latitude,
        TRY_CAST(dj->>'longitude' AS DOUBLE) as detail_longitude,
        TRY_CAST(j->>'latitude' AS DOUBLE) as search_latitude,
        TRY_CAST(j->>'longitude' AS DOUBLE) as search_longitude
    FROM joined_raw
),
enriched_location AS (
    SELECT
        *,
        {{ extract_district('raw_district', 'raw_location_approx', 'title') }} as district
    FROM extracted
),
normalized AS (
    SELECT
        source,
        source_listing_id,
        mode,
        snapshot_date,
        ingested_at,
        payload_hash,
        property_type,
        title,
        price_total,
        COALESCE(
            price_per_sqm_source,
            ROUND(price_total / NULLIF(area_sqm, 0), 2)
        ) as price_per_sqm,
        currency,
        rent_additional,
        rent_additional_currency,
        area_sqm,
        rooms,
        floor,
        building_type,
        market_type,
        seller_segment,
        seller_name,
        COALESCE(
            json_city,
            json_municipality,
            CASE
                WHEN raw_location_approx ILIKE '%kraków%' OR raw_location_approx ILIKE '%krakow%' THEN 'Kraków'
                WHEN raw_location_approx ILIKE '%wieliczka%' THEN 'Wieliczka'
                WHEN raw_location_approx ILIKE '%skawina%' THEN 'Skawina'
                WHEN raw_location_approx ILIKE '%niepołomice%' OR raw_location_approx ILIKE '%niepolomice%' THEN 'Niepołomice'
                WHEN raw_location_approx ILIKE '%zabierzów%' OR raw_location_approx ILIKE '%zabierzow%' THEN 'Zabierzów'
                WHEN raw_location_approx ILIKE '%zielonki%' THEN 'Zielonki'
                WHEN raw_location_approx ILIKE '%świątniki%' OR raw_location_approx ILIKE '%swiatniki%' THEN 'Świątniki Górne'
                WHEN district IN (
                    'Stare Miasto', 'Grzegórzki', 'Prądnik Czerwony', 'Prądnik Biały',
                    'Krowodrza', 'Bronowice', 'Zwierzyniec', 'Dębniki',
                    'Łagiewniki-Borek Fałęcki', 'Swoszowice', 'Podgórze Duchackie',
                    'Bieżanów-Prokocim', 'Podgórze', 'Czyżyny', 'Mistrzejowice',
                    'Bieńczyce', 'Wzgórza Krzesławickie', 'Nowa Huta'
                ) THEN 'Kraków'
                WHEN district IN (
                    'Wieliczka', 'Skawina', 'Niepołomice', 'Zabierzów', 'Zielonki', 'Świątniki Górne'
                ) THEN district
                ELSE NULL
            END
        ) as city,
        district,
        COALESCE(
            raw_location_approx,
            CASE
                WHEN district IN (
                    'Stare Miasto', 'Grzegórzki', 'Prądnik Czerwony', 'Prądnik Biały',
                    'Krowodrza', 'Bronowice', 'Zwierzyniec', 'Dębniki',
                    'Łagiewniki-Borek Fałęcki', 'Swoszowice', 'Podgórze Duchackie',
                    'Bieżanów-Prokocim', 'Podgórze', 'Czyżyny', 'Mistrzejowice',
                    'Bieńczyce', 'Wzgórza Krzesławickie', 'Nowa Huta'
                ) THEN 'Kraków, ' || district
                WHEN district IS NOT NULL AND (json_city IS NOT NULL OR json_municipality IS NOT NULL)
                THEN COALESCE(json_city, json_municipality) || ', ' || district
                WHEN district IS NOT NULL THEN district
                ELSE NULL
            END
        ) as location_approx,
        CASE 
            WHEN detail_latitude BETWEEN 49.5 AND 50.5 
             AND detail_longitude BETWEEN 19.3 AND 20.6 
             AND NOT (detail_latitude = 0.0 AND detail_longitude = 0.0)
            THEN detail_latitude
            WHEN search_latitude BETWEEN 49.5 AND 50.5 
             AND search_longitude BETWEEN 19.3 AND 20.6 
             AND NOT (search_latitude = 0.0 AND search_longitude = 0.0)
            THEN search_latitude
            ELSE NULL
        END as latitude,
        CASE 
            WHEN detail_latitude BETWEEN 49.5 AND 50.5 
             AND detail_longitude BETWEEN 19.3 AND 20.6 
             AND NOT (detail_latitude = 0.0 AND detail_longitude = 0.0)
            THEN detail_longitude
            WHEN search_latitude BETWEEN 49.5 AND 50.5 
             AND search_longitude BETWEEN 19.3 AND 20.6 
             AND NOT (search_latitude = 0.0 AND search_longitude = 0.0)
            THEN search_longitude
            ELSE NULL
        END as longitude
    FROM enriched_location
)
SELECT * EXCLUDE(snapshot_date, payload_hash) FROM normalized
QUALIFY ROW_NUMBER() OVER(
    PARTITION BY source, source_listing_id, mode 
    ORDER BY 
        (
            CASE WHEN price_total IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN area_sqm IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN rooms IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN floor IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN district IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN latitude IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN rent_additional IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN building_type IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN city IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN market_type IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN seller_name IS NOT NULL THEN 1 ELSE 0 END +
            CASE WHEN property_type != 'unknown' THEN 1 ELSE 0 END +
            CASE WHEN seller_segment != 'unknown' THEN 1 ELSE 0 END
        ) DESC,
        ingested_at DESC,
        payload_hash DESC NULLS LAST
) = 1

