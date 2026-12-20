-- 004: a rejected invoice can be reopened; invoice changes refresh the source record so live lists update.

ALTER TABLE invoice_actions DROP CONSTRAINT IF EXISTS invoice_actions_action_check;
ALTER TABLE invoice_actions ADD CONSTRAINT invoice_actions_action_check CHECK (action IN (
    'APPROVE', 'REJECT', 'SEND_EMAIL', 'ROUTE', 'HOLD', 'ASK_AGENT_AGAIN', 'LINK_PO', 'REOPEN'));

-- Activity polls incoming_records.updated_at. A case action changes the invoice, not the record,
-- so touch the record whenever the invoice's status or processing state changes.
CREATE OR REPLACE FUNCTION touch_source_record() RETURNS TRIGGER AS $$
BEGIN
    IF NEW.source_record_id IS NOT NULL AND (TG_OP = 'INSERT'
        OR OLD.status IS DISTINCT FROM NEW.status
        OR OLD.processing_status IS DISTINCT FROM NEW.processing_status
        OR OLD.version IS DISTINCT FROM NEW.version) THEN
        UPDATE incoming_records SET updated_at = NOW() WHERE record_id = NEW.source_record_id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_invoices_touch_record ON invoices;
CREATE TRIGGER trg_invoices_touch_record AFTER INSERT OR UPDATE ON invoices
    FOR EACH ROW EXECUTE FUNCTION touch_source_record();
