{{ config(severity='warn') }}

SELECT
    source,
    source_listing_id,
    mode,
    area_sqm
FROM {{ ref('listing_current') }}
WHERE area_sqm IS NOT NULL
  AND (area_sqm < 5 OR area_sqm > 1000)
