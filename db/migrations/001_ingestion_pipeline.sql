-- =============================================================================
-- Migration 001: ingestion pipeline (Phase 1)
-- init.sql stays the baseline; this file is applied once by app/db_migrations.py
-- and recorded in schema_migrations.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- incoming_records: more record types (internal master data)
-- -----------------------------------------------------------------------------
ALTER TABLE incoming_records DROP CONSTRAINT IF EXISTS incoming_records_record_type_check;
ALTER TABLE incoming_records ADD CONSTRAINT incoming_records_record_type_check CHECK (
    record_type IN (
        'INVOICE', 'PO', 'GR', 'EMAIL', 'CONTRACT', 'CONTRACT_AMENDMENT',
        'SUPPLIER', 'SUPPLIER_CONTACT', 'ITEM', 'UOM_CONVERSION', 'MATCHING_RULE', 'USER',
        'UNKNOWN'
    )
);

-- -----------------------------------------------------------------------------
-- incoming_records: pipeline bookkeeping columns
-- -----------------------------------------------------------------------------
ALTER TABLE incoming_records
    ADD COLUMN batch_id               UUID,
    ADD COLUMN source_filename        VARCHAR(255),
    ADD COLUMN source_channel         VARCHAR(10)  NOT NULL DEFAULT 'EXTERNAL'
        CHECK (source_channel IN ('INTERNAL', 'EXTERNAL')),
    ADD COLUMN trace_id               VARCHAR(100),
    ADD COLUMN priority               SMALLINT     NOT NULL DEFAULT 50,
    ADD COLUMN attempt_count          INTEGER      NOT NULL DEFAULT 0,
    ADD COLUMN next_attempt_at        TIMESTAMPTZ,
    ADD COLUMN guardrail_details      JSONB,
    ADD COLUMN classification_details JSONB,
    ADD COLUMN review_reason          VARCHAR(50)
        CHECK (review_reason IN (
            'GUARDRAIL_UNCERTAIN', 'POSSIBLE_DUPLICATE', 'MASTER_DATA_CHANGE',
            'EXTERNAL_MASTER_DATA', 'EXTRACTION_INCOMPLETE'
        )),
    ADD COLUMN review_details         JSONB,
    ADD COLUMN risk_level             VARCHAR(10)  NOT NULL DEFAULT 'NONE'
        CHECK (risk_level IN ('NONE', 'LOW', 'MEDIUM', 'HIGH')),
    ADD COLUMN updated_at             TIMESTAMPTZ  NOT NULL DEFAULT NOW();

-- The hash includes the channel, so it is globally unique.
DROP INDEX IF EXISTS idx_incoming_records_content_hash;
CREATE UNIQUE INDEX uq_incoming_records_content_hash ON incoming_records (content_hash);

CREATE INDEX idx_incoming_records_batch       ON incoming_records (batch_id);
CREATE INDEX idx_incoming_records_updated_at  ON incoming_records (updated_at);
CREATE INDEX idx_incoming_records_queue       ON incoming_records (processing_status, priority, ingested_at);
CREATE INDEX idx_incoming_records_review      ON incoming_records (review_reason) WHERE review_reason IS NOT NULL;

-- Keep updated_at current on every change (the dashboard polls on it).
CREATE OR REPLACE FUNCTION set_updated_at() RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = clock_timestamp();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_incoming_records_updated_at
    BEFORE UPDATE ON incoming_records
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- -----------------------------------------------------------------------------
-- invoices: normalised number for duplicate detection
-- -----------------------------------------------------------------------------
ALTER TABLE invoices ADD COLUMN invoice_number_normalized VARCHAR(100);
CREATE INDEX idx_invoices_supplier_number_norm ON invoices (supplier_id, invoice_number_normalized);

-- -----------------------------------------------------------------------------
-- audit_logs: timeline lookups per record
-- -----------------------------------------------------------------------------
CREATE INDEX idx_audit_logs_record ON audit_logs (record_id, created_at);

-- -----------------------------------------------------------------------------
-- risk_signals: advisory only, never blocks or changes data
-- -----------------------------------------------------------------------------
CREATE TABLE risk_signals (
    signal_id     UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    record_id     UUID          NOT NULL REFERENCES incoming_records (record_id),
    invoice_id    UUID          REFERENCES invoices (invoice_id),
    email_id      UUID          REFERENCES emails (email_id),
    supplier_id   UUID          REFERENCES suppliers (supplier_id),
    signal_code   VARCHAR(50)   NOT NULL CHECK (signal_code IN (
        'BANK_DETAILS_CHANGE_REQUEST', 'BANK_MISMATCH_VS_MASTER',
        'UNVERIFIED_SENDER', 'SENDER_DOMAIN_MISMATCH',
        'URGENCY_PRESSURE', 'POSSIBLE_DUPLICATE_INVOICE',
        'PROMPT_INJECTION_ATTEMPT', 'NEW_SUPPLIER_DETAILS',
        'MASTER_DATA_CHANGE_REQUEST'
    )),
    severity      VARCHAR(10)   NOT NULL CHECK (severity IN ('LOW', 'MEDIUM', 'HIGH')),
    source        VARCHAR(10)   NOT NULL CHECK (source IN ('RULE', 'LLM')),
    detector      VARCHAR(100)  NOT NULL,
    evidence      JSONB         NOT NULL DEFAULT '{}',
    explanation   TEXT          NOT NULL,
    status        VARCHAR(20)   NOT NULL DEFAULT 'OPEN'
        CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'DISMISSED')),
    reviewed_by   VARCHAR(150),
    review_note   TEXT,
    reviewed_at   TIMESTAMPTZ,
    trace_id      VARCHAR(100),
    created_at    TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_risk_signals_record   ON risk_signals (record_id);
CREATE INDEX idx_risk_signals_status   ON risk_signals (status, severity);
CREATE INDEX idx_risk_signals_code     ON risk_signals (signal_code);
CREATE INDEX idx_risk_signals_invoice  ON risk_signals (invoice_id);
CREATE INDEX idx_risk_signals_supplier ON risk_signals (supplier_id);
