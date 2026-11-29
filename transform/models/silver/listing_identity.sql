-- depends_on: {{ ref('listing_versions') }}
{{ config(
    materialized='table'
) }}

WITH bronze_history AS (
    SELECT 
        source, 
        source_listing_id, 
        mode, 
        MIN(ingested_at) as first_seen_at, 
        MAX(ingested_at) as last_seen_at,
        MAX(snapshot_date) as last_snapshot_date
    FROM {{ source('bronze', 'rent_bronze') }}
    GROUP BY source, source_listing_id, mode
    UNION ALL
    SELECT 
        source, 
        source_listing_id, 
        mode, 
        MIN(ingested_at) as first_seen_at, 
        MAX(ingested_at) as last_seen_at,
        MAX(snapshot_date) as last_snapshot_date
    FROM {{ source('bronze', 'sale_bronze') }}
    GROUP BY source, source_listing_id, mode
),
combined_history AS (
    SELECT 
        source,
        source_listing_id,
        mode,
        MIN(first_seen_at) as first_seen_at,
        MAX(last_seen_at) as last_seen_at,
        MAX(last_snapshot_date) as last_snapshot_date
    FROM bronze_history
    GROUP BY source, source_listing_id, mode
),
mode_daily_counts AS (
    SELECT
        mode,
        snapshot_date,
        COUNT(DISTINCT (source, source_listing_id)) as daily_count
    FROM {{ source('bronze', 'rent_bronze') }}
    GROUP BY mode, snapshot_date
    UNION ALL
    SELECT
        mode,
        snapshot_date,
        COUNT(DISTINCT (source, source_listing_id)) as daily_count
    FROM {{ source('bronze', 'sale_bronze') }}
    GROUP BY mode, snapshot_date
),
mode_baseline AS (
    SELECT
        mode,
        snapshot_date,
        daily_count,
        COUNT(*) OVER (
            PARTITION BY mode
            ORDER BY snapshot_date ASC
            ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING
        ) as prior_days,
        MEDIAN(daily_count) OVER (
            PARTITION BY mode
            ORDER BY snapshot_date ASC
            ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING
        ) as trailing_7d_median
    FROM mode_daily_counts
),
mode_snapshot_dates AS (
    SELECT
        mode,
        snapshot_date
    FROM mode_baseline
    WHERE prior_days < 3
       OR daily_count >= 0.6 * trailing_7d_median
),
ranked_snapshots AS (
    SELECT
        mode,
        snapshot_date,
        DENSE_RANK() OVER (PARTITION BY mode ORDER BY snapshot_date DESC) as snapshot_rank
    FROM mode_snapshot_dates
),
mode_cutoffs AS (
    SELECT
        mode,
        MIN(snapshot_date) as active_cutoff_date
    FROM ranked_snapshots
    WHERE snapshot_rank <= 2
    GROUP BY mode
),
active_status AS (
    SELECT 
        source,
        source_listing_id,
        mode,
        dbt_valid_to
    FROM {{ ref('listing_versions') }}
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY source, source_listing_id, mode 
        ORDER BY dbt_valid_from DESC, (dbt_valid_to IS NULL) DESC
    ) = 1
)
SELECT 
    h.source,
    h.source_listing_id,
    h.mode,
    h.first_seen_at,
    h.last_seen_at,
    COALESCE(h.last_snapshot_date >= mc.active_cutoff_date, FALSE) as is_active,
    CASE 
        WHEN COALESCE(h.last_snapshot_date >= mc.active_cutoff_date, FALSE) THEN NULL
        ELSE COALESCE(a.dbt_valid_to, h.last_seen_at)
    END as delisted_at
FROM combined_history h
LEFT JOIN mode_cutoffs mc
    ON h.mode = mc.mode
LEFT JOIN active_status a 
    ON h.source = a.source 
    AND h.source_listing_id = a.source_listing_id 
    AND h.mode = a.mode
