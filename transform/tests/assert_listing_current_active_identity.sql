SELECT
    c.source,
    c.source_listing_id,
    c.mode
FROM {{ ref('listing_current') }} c
LEFT JOIN {{ ref('listing_identity') }} i
  ON c.source = i.source
 AND c.source_listing_id = i.source_listing_id
 AND c.mode = i.mode
WHERE i.source_listing_id IS NULL
   OR i.is_active IS DISTINCT FROM TRUE
