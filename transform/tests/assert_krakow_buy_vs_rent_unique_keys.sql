SELECT 'int_listing_daily_state' AS model_name, COUNT(*) AS dup_rows
FROM (
    SELECT snapshot_date, source, source_listing_id, mode
    FROM {{ ref('int_listing_daily_state') }}
    GROUP BY 1, 2, 3, 4
    HAVING COUNT(*) > 1
)
HAVING COUNT(*) > 0

UNION ALL

SELECT 'gold_h3_daily_metrics' AS model_name, COUNT(*) AS dup_rows
FROM (
    SELECT snapshot_date, h3_resolution, h3_cell, mode, property_type
    FROM {{ ref('gold_h3_daily_metrics') }}
    GROUP BY 1, 2, 3, 4, 5
    HAVING COUNT(*) > 1
)
HAVING COUNT(*) > 0

UNION ALL

SELECT 'gold_area_trends' AS model_name, COUNT(*) AS dup_rows
FROM (
    SELECT period_grain, period_date, city, district, mode, property_type
    FROM {{ ref('gold_area_trends') }}
    GROUP BY 1, 2, 3, 4, 5, 6
    HAVING COUNT(*) > 1
)
HAVING COUNT(*) > 0

UNION ALL

SELECT 'krakow_buy_vs_rent_h3' AS model_name, COUNT(*) AS dup_rows
FROM (
    SELECT h3_resolution, h3_cell, property_type
    FROM {{ ref('krakow_buy_vs_rent_h3') }}
    GROUP BY 1, 2, 3
    HAVING COUNT(*) > 1
)
HAVING COUNT(*) > 0

UNION ALL

SELECT 'krakow_buy_vs_rent_district' AS model_name, COUNT(*) AS dup_rows
FROM (
    SELECT city, district, property_type
    FROM {{ ref('krakow_buy_vs_rent_district') }}
    GROUP BY 1, 2, 3
    HAVING COUNT(*) > 1
)
HAVING COUNT(*) > 0

UNION ALL

SELECT 'listing_value_opportunities' AS model_name, COUNT(*) AS dup_rows
FROM (
    SELECT source, source_listing_id, mode
    FROM {{ ref('listing_value_opportunities') }}
    GROUP BY 1, 2, 3
    HAVING COUNT(*) > 1
)
HAVING COUNT(*) > 0
