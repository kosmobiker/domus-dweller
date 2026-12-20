SELECT 'int_listing_daily_state' AS model_name, COUNT(*) AS bad_rows
FROM {{ ref('int_listing_daily_state') }}
WHERE property_type NOT IN ('flat', 'house')
HAVING COUNT(*) > 0

UNION ALL

SELECT 'krakow_buy_vs_rent_h3' AS model_name, COUNT(*) AS bad_rows
FROM {{ ref('krakow_buy_vs_rent_h3') }}
WHERE property_type NOT IN ('flat', 'house')
HAVING COUNT(*) > 0

UNION ALL

SELECT 'listing_value_opportunities' AS model_name, COUNT(*) AS bad_rows
FROM {{ ref('listing_value_opportunities') }}
WHERE property_type NOT IN ('flat', 'house')
HAVING COUNT(*) > 0

UNION ALL

SELECT 'gold_h3_daily_metrics' AS model_name, COUNT(*) AS bad_rows
FROM {{ ref('gold_h3_daily_metrics') }}
WHERE property_type NOT IN ('flat', 'house')
HAVING COUNT(*) > 0

UNION ALL

SELECT 'gold_area_trends' AS model_name, COUNT(*) AS bad_rows
FROM {{ ref('gold_area_trends') }}
WHERE property_type NOT IN ('flat', 'house')
HAVING COUNT(*) > 0

UNION ALL

SELECT 'krakow_buy_vs_rent_district' AS model_name, COUNT(*) AS bad_rows
FROM {{ ref('krakow_buy_vs_rent_district') }}
WHERE property_type NOT IN ('flat', 'house')
HAVING COUNT(*) > 0
