-- =====================================================================
-- 002_ounass_95.sql  -  Ounass: count strong name matches, not only confirmed ones
-- =====================================================================
-- 2026-12-04 (owner, option 2: "for the ounass design match with 95%" -> "2"):
--   Ounass has no barcodes, so its links are made by name only. Until now
--   (001_schema.sql) an Ounass price counted ONLY when a person confirmed the link.
--   From this file on it also counts when:
--     - the name match score is 95% or more, AND
--     - both sides are the same kind: tester with tester, gift set with gift set
--       (example kept out: CRD1027 "Millesime Imperial Tester" linked to the normal
--        100 ml bottle at score 1.0), AND
--     - the Ounass name does not say "tester".
--   Shops with barcodes are unchanged. Confirmed links always count, as before.
--
-- Only the rule inside the view changes. The columns stay exactly the same, so
-- pricing.v_suggested_price and the page view keep working without changes.
-- Runs once (remembered in public.newdb_migrations) with the next /newdb run.

CREATE OR REPLACE VIEW competitor.v_valid_prices AS
SELECT m.product_id, m.shop_code, s.name AS shop_name, l.id AS listing_id,
       l.price_inc_vat, l.last_success_at, m.confirmed, m.method
  FROM competitor.matches m
  JOIN competitor.listings l ON l.id = m.listing_id
  JOIN competitor.shops    s ON s.code = m.shop_code
  JOIN core.products       p ON p.id = m.product_id
 WHERE s.used_for_pricing AND s.active
   AND l.stock_status = 'in_stock'
   AND l.check_status = 'ok'
   AND l.price_inc_vat > 0
   AND l.last_success_at >= now() - make_interval(days => s.max_age_days)
   AND (s.has_gtin                                   -- shops with barcodes: as before
        OR m.confirmed                               -- a person confirmed the link: as before
        OR (m.score >= 0.95                          -- NEW: strong name match (95%+) ...
            AND l.is_tester   = p.is_tester          -- ... tester only with tester
            AND l.is_gift_set = p.is_gift_set        -- ... gift set only with gift set
            AND l.name !~* '\mtester\M'));           -- ... and the Ounass name does not say "tester"
