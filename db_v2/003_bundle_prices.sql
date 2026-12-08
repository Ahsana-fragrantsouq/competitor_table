-- =====================================================================
-- 003 - typed bundle prices per market (2026-12-07 on test as 002, production 2026-12-08 as 003:
-- production already has 002_ounass_95.sql)
--
-- User: "yes add price boxes like item master" (bundle Edit gets the 5 market
-- price boxes + crossed-out price boxes). The owner chose a NEW TABLE, one row
-- per bundle per market - the same pattern as core.product_listings.
--
-- A row only exists when an admin TYPED a price or a crossed-out price for that
-- market. No row / empty value = automatic (the perfumes' prices in that market
-- x quantity minus the bundle's discount; crossed-out = the perfumes' total).
-- Read and written by bundle.py SECTION 11. Runs ONCE (public.newdb_migrations).
-- =====================================================================

CREATE TABLE IF NOT EXISTS sales.bundle_prices (
  bundle_id         BIGINT NOT NULL REFERENCES sales.bundles ON DELETE CASCADE,
  channel_code      TEXT   NOT NULL REFERENCES core.channels,   -- web_uae, web_asia, web_kuwait, web_america, web_qatar
  price             NUMERIC(12,2) CHECK (price > 0),             -- NULL = automatic price
  compare_at_price  NUMERIC(12,2) CHECK (compare_at_price >= 0), -- NULL = automatic crossed-out price
  updated_by        TEXT,
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (bundle_id, channel_code),
  CHECK (price IS NOT NULL OR compare_at_price IS NOT NULL)      -- nothing typed = no row
);
