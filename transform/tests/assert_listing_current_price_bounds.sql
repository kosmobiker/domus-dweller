{{ config(severity='warn') }}

SELECT
    source,
    source_listing_id,
    mode,
    price_total
FROM {{ ref('listing_current') }}
WHERE price_total IS NOT NULL
  AND (price_total < 100 OR price_total > 12000000)
