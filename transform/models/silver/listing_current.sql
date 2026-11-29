-- depends_on: {{ ref('listing_versions') }}
-- depends_on: {{ ref('listing_identity') }}
WITH latest_version AS (
    SELECT *
    FROM {{ ref('listing_versions') }}
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY source, source_listing_id, mode
        ORDER BY dbt_valid_from DESC, (dbt_valid_to IS NULL) DESC
    ) = 1
)
SELECT v.* REPLACE (
    COALESCE(
        NULLIF(TRIM(v.property_type), ''),
        {{ infer_property_type_from_title("v.title", "v.mode") }}
    ) AS property_type
)
FROM latest_version v
JOIN {{ ref('listing_identity') }} i
  ON v.source = i.source
 AND v.source_listing_id = i.source_listing_id
 AND v.mode = i.mode
WHERE i.is_active = TRUE
