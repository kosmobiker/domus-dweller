# notebooks

Jupyter notebooks for exploratory analysis after data lands in MotherDuck.

Expected notebook themes:

- rent vs sale trends
- flat vs house comparisons
- H3 cell exploration
- municipality and district comparisons
- listing-level price history

> **Status Note:** Saved outputs in `eda_motherduck_raw.ipynb` are from `2026-07-18` (pre-branch schema, prior to `bronze.listing_details` and `property_type`) and need re-running plus query updates (filtering by `property_type` and sanity bounds, and reporting `seller_segment` value distribution instead of non-null counts) once the updated Silver models are deployed.
