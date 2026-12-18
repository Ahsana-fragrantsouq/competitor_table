-- =====================================================================
-- 004 - two order fields the design does not have (2026-12-11; on the TEST copy this is 003_order_extras.sql)
--
-- CRM step 1 (orders). The user's order list has "Shopify order no" and
-- "order packing slip". User (2026-12-11): the Shopify order no is DIFFERENT
-- from our order number ("different"), and the packing slip is a FILE in
-- Airtable; chosen: copy the PDF to Cloudinary and keep that lasting link.
--   shopify_order_no  Airtable Orders "Shopify order id" (#1390)
--   packing_slip_url  Cloudinary link of the "Order Packing Slip" PDF
-- Filled by newdb.py SECTION 3m (/newdb-orders/test|run). Runs ONCE
-- (public.newdb_migrations).
-- =====================================================================

ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS shopify_order_no TEXT;
ALTER TABLE sales.orders ADD COLUMN IF NOT EXISTS packing_slip_url TEXT;
