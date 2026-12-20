-- =============================================================================
-- 003: finding the PO for an invoice that has none (or a wrong one)
--
-- pg_trgm ships with Postgres (contrib): trigram similarity for item descriptions,
-- supplier names and PO numbers. No external service, explainable scores.
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Text an invoice line is compared with: the item's name and description.
CREATE INDEX IF NOT EXISTS idx_items_text_trgm
    ON items USING gin ((item_name || ' ' || COALESCE(description, '')) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_items_sku_trgm ON items USING gin (sku gin_trgm_ops);
-- Typos in a PO number ("PO-2026-0140" for "PO-2026-0104").
CREATE INDEX IF NOT EXISTS idx_purchase_orders_number_trgm ON purchase_orders USING gin (po_number gin_trgm_ops);
-- Supplier named on the invoice but not coded.
CREATE INDEX IF NOT EXISTS idx_suppliers_name_trgm ON suppliers USING gin (supplier_name gin_trgm_ops);

-- A person links an invoice to a PO (a candidate, or one they typed).
ALTER TABLE invoice_actions DROP CONSTRAINT IF EXISTS invoice_actions_action_check;
ALTER TABLE invoice_actions ADD CONSTRAINT invoice_actions_action_check CHECK (action IN (
    'APPROVE', 'REJECT', 'SEND_EMAIL', 'ROUTE', 'HOLD', 'ASK_AGENT_AGAIN', 'LINK_PO'));
