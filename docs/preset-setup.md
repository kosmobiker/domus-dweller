# Preset Starter + MotherDuck Setup (Kraków Buy vs Rent)

Preset Starter (managed Apache Superset free tier) connects directly to MotherDuck `my_db` over DuckDB SQLAlchemy and renders H3 hexagon choropleths and listing scatterplots without PostGIS or paid map tiles.

## 1. Connect Preset to MotherDuck

In Preset Workspace -> **Settings -> Database Connections -> + Database -> Other**:

- **SQLAlchemy URI**:
  ```text
  duckdb:///md:my_db
  ```
- **Engine Parameters** (**Advanced -> Other -> Engine Parameters**):
  ```json
  {
    "connect_args": {
      "config": {
        "motherduck_token": "<YOUR_MOTHERDUCK_TOKEN>"
      }
    }
  }
  ```
  (Alternatively pass the token via URI query string `duckdb:///md:my_db?motherduck_token=<YOUR_MOTHERDUCK_TOKEN>`.)
- Enable **Expose in SQL Lab** and test the connection.

## 2. Recommended Gold Datasets (`gold` schema)

1. `gold.krakow_buy_vs_rent_h3` — Primary H3 hex map (`res8` overview + `res9` zoomed-in micro-neighborhoods) with precomputed `polygon_lonlat_json`, `center_lat`/`center_lon`, active + 30-day rolling benchmarks (`r30d_*`), base & total monthly rent, gross rental yield (`gross_rental_yield_pct`), payback (`price_to_rent_years`), and 50 m² normalized comparisons.
2. `gold.krakow_buy_vs_rent_district` — District leaderboard (`Stare Miasto`, `Podgórze`, `Krowodrza`, `Bieńczyce`, `Nowa Huta`, etc.) with 30-day new/changed activity and primary/private shares.
3. `gold.gold_area_trends` — Daily and weekly price/m² and rolling 30/90-day time series by city and district.
4. `gold.listing_value_opportunities` — Active Kraków-corridor listings with local H3/district discount % (`price_vs_benchmark_pct`), implied gross rental yield (`estimated_listing_gross_yield_pct`), days on market, and clickable `source_url`.

## 3. Recommended 4-Chart Dashboard: "Kraków Buy vs Rent"

Create a **Dashboard Filter** Bar first (`city` / `is_krakow_city = TRUE`, `property_type = 'flat'` default, toggleable to `'house'`).

### Chart 1 — Hero Hex Map (`deck.gl Polygon`)
- **Dataset**: `gold.krakow_buy_vs_rent_h3`
- **Filters**: `is_krakow_city = TRUE`, `property_type = 'flat'`, `h3_resolution = 8`, `has_reliable_sample_5 = TRUE` (switch `h3_resolution = 9` + `has_min_sample_3 = TRUE` or `r30d_rent_count >= 5 AND r30d_sale_count >= 5` for micro-areas)
- **Polygon Column**: `polygon_lonlat_json` (**Encoding**: `json`)
- **Metric (Fill Color / Elevation)**: `MAX(gross_rental_yield_pct)` or `MAX(price_to_rent_years)` (higher yield / lower payback years = buying relatively more attractive; lower yield / >22 yrs = renting cheaper relative to purchase price)
- **Tooltip Columns**: `primary_district`, `buy_vs_rent_signal`, `gross_rental_yield_pct`, `price_to_rent_years`, `sale_median_per_sqm`, `rent_median_base_per_sqm`, `rent_median_total_monthly`, `est_50sqm_buy_price`, `est_50sqm_rent_total_monthly`, `rent_listing_count`, `sale_listing_count`

### Chart 2 — District Leaderboard (`Bar Chart` or `Table`)
- **Dataset**: `gold.krakow_buy_vs_rent_district`
- **Filters**: `is_krakow_city = TRUE`, `property_type = 'flat'`, `min_side_sample_count >= 5`
- **X / Group**: `district`, sorted by `gross_rental_yield_pct DESC`
- **Metrics**: `gross_rental_yield_pct`, `price_to_rent_years`, `sale_median_per_sqm`, `rent_median_base_per_sqm`, `rent_median_total_monthly`

### Chart 3 — District Price Trends (`Line Chart`)
- **Dataset**: `gold.gold_area_trends`
- **Filters**: `period_grain = 'weekly'`, `is_krakow_city = TRUE`, `property_type = 'flat'`
- **X**: `period_date` | **Series**: `district` | **Metric**: `MAX(median_price_per_sqm)` (faceted or filtered by `mode IN ('sale', 'rent')`)

### Chart 4 — Underpriced / High-Yield Listings (`deck.gl Scatterplot` + `Table`)
- **Dataset**: `gold.listing_value_opportunities`
- **Filters**: `is_krakow_city = TRUE`, `mode = 'sale'`, `property_type = 'flat'`, `benchmark_scope = 'h3_res8'`
- **Lat/Lon**: `latitude`, `longitude`
- **Table Columns**: `district`, `title`, `price_total`, `area_sqm`, `price_per_sqm`, `local_benchmark_price_sqm`, `price_vs_benchmark_pct`, `estimated_listing_gross_yield_pct`, `days_on_market`, `source_url`
