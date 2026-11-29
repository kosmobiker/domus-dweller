-- depends_on: {{ ref('stg_bronze_listings') }}
{% snapshot listing_versions %}
{{
    config(
      target_schema='silver',
      unique_key="source || '-' || source_listing_id || '-' || mode",
      strategy='check',
      check_cols=['property_type', 'price_total', 'rent_additional', 'area_sqm', 'rooms', 'floor', 'district', 'city', 'latitude', 'longitude', 'building_type', 'market_type', 'seller_segment'],
      invalidate_hard_deletes=True
    )
}}

SELECT * FROM {{ ref('stg_bronze_listings') }}

{% endsnapshot %}
