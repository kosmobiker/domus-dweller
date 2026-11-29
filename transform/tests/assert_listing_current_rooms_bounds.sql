{{ config(severity='warn') }}

SELECT
    source,
    source_listing_id,
    mode,
    rooms
FROM {{ ref('listing_current') }}
WHERE rooms IS NOT NULL
  AND (rooms < 1 OR rooms > 20)
