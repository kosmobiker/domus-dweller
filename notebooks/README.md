# notebooks

Jupyter notebooks for exploratory analysis after data lands in MotherDuck.

Expected notebook themes:

- rent vs sale trends
- flat vs house comparisons
- H3 cell exploration
- municipality and district comparisons
- listing-level price history

> **Status Note:** Executed live against MotherDuck `my_db` on `2026-11-29` after `make enrich-local` (`4,532` `ok` / `4,737` rows in `bronze.listing_details`) and `make silver-sync`. `eda_motherduck_raw.ipynb` now contains `matplotlib` + `seaborn` charts and stratified, validity-filtered EDA covering inventory (`bronze.*`, `silver.*`), coverage gates + Kraków-scope vs spillover diagnostics, outlier audit, rent/sale market prices, district/municipality medians, `listing_versions` SCD transitions, and `detail_params` enrichment potential.
