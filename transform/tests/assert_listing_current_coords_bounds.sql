{{ config(severity='warn') }}

SELECT
    source,
    source_listing_id,
    mode,
    latitude,
    longitude
FROM {{ ref('listing_current') }}
WHERE (latitude IS NOT NULL OR longitude IS NOT NULL)
  AND NOT COALESCE(
      latitude BETWEEN 49.5 AND 50.5
      AND longitude BETWEEN 19.3 AND 20.6
      AND NOT (latitude = 0.0 AND longitude = 0.0),
      FALSE
  )
