SELECT
    source,
    source_listing_id,
    mode,
    COUNT(*) AS row_count
FROM {{ ref('listing_identity') }}
GROUP BY source, source_listing_id, mode
HAVING COUNT(*) > 1
