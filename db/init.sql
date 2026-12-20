-- =============================================================================
-- ORVANE INDUSTRIAL - POSTGRESQL DATABASE SCHEMA
-- 26 tables | PostgreSQL 16
-- =============================================================================

-- Enable UUID generation
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- =============================================================================
-- 1. users
-- Must be created early; referenced by contract_amendments.approved_by
-- =============================================================================
CREATE TABLE users (
    user_id          UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    name             VARCHAR(150)  NOT NULL,
    email            VARCHAR(255)  NOT NULL UNIQUE,
    role             VARCHAR(30)   NOT NULL CHECK (role IN ('AP_APPROVER', 'BUYER', 'WAREHOUSE_USER', 'SUPPLIER_MASTER', 'AUDITOR')),
    is_active        BOOLEAN       NOT NULL DEFAULT TRUE
);

-- =============================================================================
-- 2. items
-- =============================================================================
CREATE TABLE items (
    item_id      UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    sku          VARCHAR(50)   NOT NULL UNIQUE,
    item_name    VARCHAR(255)  NOT NULL,
    description  TEXT,
    base_uom     VARCHAR(20)   NOT NULL
);

-- =============================================================================
-- 3. suppliers
-- =============================================================================
CREATE TABLE suppliers (
    supplier_id          UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_code        VARCHAR(50)   NOT NULL UNIQUE,
    supplier_name        VARCHAR(255)  NOT NULL,
    tax_id               VARCHAR(50)   NOT NULL,
    bank_account         VARCHAR(50)   NOT NULL,
    ifsc_code            VARCHAR(20)   NOT NULL,
    beneficiary_name     VARCHAR(255)  NOT NULL,
    payment_terms_days   INTEGER       NOT NULL,
    status               VARCHAR(20)   NOT NULL CHECK (status IN ('ACTIVE', 'BLOCKED', 'INACTIVE')),
    version              INTEGER       NOT NULL DEFAULT 1
);

-- =============================================================================
-- 4. supplier_contacts
-- =============================================================================
CREATE TABLE supplier_contacts (
    contact_id      UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_id     UUID          NOT NULL REFERENCES suppliers (supplier_id),
    contact_name    VARCHAR(150)  NOT NULL,
    email           VARCHAR(255)  NOT NULL,
    phone           VARCHAR(30),
    is_verified     BOOLEAN       NOT NULL DEFAULT FALSE,
    is_active       BOOLEAN       NOT NULL DEFAULT TRUE,
    version         INTEGER       NOT NULL DEFAULT 1
);

-- =============================================================================
-- 5. uom_conversions
-- =============================================================================
CREATE TABLE uom_conversions (
    conversion_id      UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    item_id            UUID           NOT NULL REFERENCES items (item_id),
    from_uom           VARCHAR(20)    NOT NULL,
    to_uom             VARCHAR(20)    NOT NULL,
    conversion_factor  NUMERIC(18,6)  NOT NULL,
    UNIQUE (item_id, from_uom, to_uom)
);

-- =============================================================================
-- 6. incoming_records
-- Central intake table; referenced by most domain tables via source_record_id
-- =============================================================================
CREATE TABLE incoming_records (
    record_id           UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    raw_payload         JSONB         NOT NULL,
    record_type         VARCHAR(30)   NOT NULL CHECK (record_type IN ('INVOICE', 'PO', 'GR', 'EMAIL', 'CONTRACT', 'CONTRACT_AMENDMENT', 'UNKNOWN')),
    guardrail_status    VARCHAR(20)   NOT NULL DEFAULT 'PENDING' CHECK (guardrail_status IN ('PENDING', 'PASSED', 'FAILED')),
    processing_status   VARCHAR(30)   NOT NULL DEFAULT 'PENDING' CHECK (processing_status IN ('PENDING', 'PROCESSING', 'PROCESSED', 'IRRELEVANT', 'REJECTED', 'FAILED', 'REVIEW_REQUIRED')),
    processing_remarks  TEXT,
    content_hash        VARCHAR(64)   NOT NULL,
    ingested_at         TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    processed_at        TIMESTAMPTZ
);

-- =============================================================================
-- 7. contracts
-- =============================================================================
CREATE TABLE contracts (
    contract_id           UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    contract_number       VARCHAR(50)    NOT NULL UNIQUE,
    supplier_id           UUID           NOT NULL REFERENCES suppliers (supplier_id),
    effective_from        DATE           NOT NULL,
    effective_to          DATE           NOT NULL,
    currency              CHAR(3)        NOT NULL,
    minimum_order_value   NUMERIC(18,2),
    payment_terms_days    INTEGER        NOT NULL,
    terms_and_conditions  TEXT,
    status                VARCHAR(20)    NOT NULL CHECK (status IN ('ACTIVE', 'EXPIRED', 'DRAFT', 'TERMINATED')),
    source_record_id      UUID           NOT NULL REFERENCES incoming_records (record_id),
    version               INTEGER        NOT NULL DEFAULT 1
);

-- =============================================================================
-- 8. contract_lines
-- =============================================================================
CREATE TABLE contract_lines (
    contract_line_id        UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    contract_id             UUID           NOT NULL REFERENCES contracts (contract_id),
    item_id                 UUID           NOT NULL REFERENCES items (item_id),
    agreed_unit_price       NUMERIC(18,6)  NOT NULL,
    uom                     VARCHAR(20)    NOT NULL,
    minimum_order_quantity  NUMERIC(18,6),
    order_multiple          NUMERIC(18,6),
    payment_terms_days      INTEGER
);

-- =============================================================================
-- 9. contract_amendments
-- =============================================================================
CREATE TABLE contract_amendments (
    amendment_id       UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    contract_line_id   UUID           NOT NULL REFERENCES contract_lines (contract_line_id),
    revised_unit_price NUMERIC(18,6)  NOT NULL,
    effective_from     DATE           NOT NULL,
    effective_to       DATE,
    reason             TEXT           NOT NULL,
    approved_by        UUID           NOT NULL REFERENCES users (user_id),
    approved_at        TIMESTAMPTZ    NOT NULL,
    status             VARCHAR(20)    NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    source_record_id   UUID           NOT NULL REFERENCES incoming_records (record_id)
);

-- =============================================================================
-- 10. purchase_orders
-- =============================================================================
CREATE TABLE purchase_orders (
    po_id                UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    po_number            VARCHAR(50)    NOT NULL UNIQUE,
    supplier_id          UUID           NOT NULL REFERENCES suppliers (supplier_id),
    buyer_email          VARCHAR(255)   NOT NULL,
    order_date           DATE           NOT NULL,
    currency             CHAR(3)        NOT NULL,
    freight_amount       NUMERIC(18,2)  NOT NULL DEFAULT 0,
    total_amount         NUMERIC(18,2)  NOT NULL,
    payment_terms_days   INTEGER        NOT NULL,
    status               VARCHAR(30)    NOT NULL CHECK (status IN ('OPEN', 'PARTIALLY_RECEIVED', 'FULLY_RECEIVED', 'CLOSED', 'CANCELLED')),
    processing_status    VARCHAR(30)    NOT NULL DEFAULT 'PENDING',
    source_record_id     UUID           NOT NULL REFERENCES incoming_records (record_id),
    version              INTEGER        NOT NULL DEFAULT 1
);

-- =============================================================================
-- 11. purchase_order_lines
-- =============================================================================
CREATE TABLE purchase_order_lines (
    po_line_id           UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    po_id                UUID           NOT NULL REFERENCES purchase_orders (po_id),
    line_number          INTEGER        NOT NULL,
    item_id              UUID           NOT NULL REFERENCES items (item_id),
    contract_line_id     UUID           REFERENCES contract_lines (contract_line_id),
    quantity             NUMERIC(18,6)  NOT NULL,
    uom                  VARCHAR(20)    NOT NULL,
    unit_price           NUMERIC(18,6)  NOT NULL,
    tax_rate             NUMERIC(6,3)   NOT NULL DEFAULT 0,
    line_amount          NUMERIC(18,2)  NOT NULL,
    payment_terms_days   INTEGER,
    UNIQUE (po_id, line_number)
);

-- =============================================================================
-- 12. goods_receipts
-- =============================================================================
CREATE TABLE goods_receipts (
    gr_id              UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    gr_number          VARCHAR(50)  NOT NULL UNIQUE,
    po_id              UUID         NOT NULL REFERENCES purchase_orders (po_id),
    receipt_date       DATE         NOT NULL,
    status             VARCHAR(30)  NOT NULL CHECK (status IN ('PENDING_INSPECTION', 'POSTED', 'REVERSED', 'CANCELLED')),
    processing_status  VARCHAR(30)  NOT NULL DEFAULT 'PENDING',
    source_record_id   UUID         NOT NULL REFERENCES incoming_records (record_id),
    version            INTEGER      NOT NULL DEFAULT 1
);

-- =============================================================================
-- 13. goods_receipt_lines
-- =============================================================================
CREATE TABLE goods_receipt_lines (
    gr_line_id          UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    gr_id               UUID           NOT NULL REFERENCES goods_receipts (gr_id),
    po_line_id          UUID           NOT NULL REFERENCES purchase_order_lines (po_line_id),
    received_quantity   NUMERIC(18,6)  NOT NULL,
    rejected_quantity   NUMERIC(18,6)  NOT NULL DEFAULT 0,
    returned_quantity   NUMERIC(18,6)  NOT NULL DEFAULT 0,
    uom                 VARCHAR(20)    NOT NULL
);

-- =============================================================================
-- 14. invoices
-- Self-referential FK (original_invoice_id) added after table creation
-- =============================================================================
CREATE TABLE invoices (
    invoice_id               UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_number           VARCHAR(100)   NOT NULL,
    reported_po_number       VARCHAR(50),
    po_id                    UUID           REFERENCES purchase_orders (po_id),
    supplier_id              UUID           REFERENCES suppliers (supplier_id),
    reported_supplier_code   VARCHAR(50),
    reported_supplier_name   VARCHAR(255)   NOT NULL,
    reported_tax_id          VARCHAR(50),
    reported_bank_account    VARCHAR(50),
    reported_ifsc_code       VARCHAR(20),
    reported_contact_email   VARCHAR(255),
    invoice_date             DATE           NOT NULL,
    currency                 CHAR(3)        NOT NULL,
    subtotal                 NUMERIC(18,2)  NOT NULL,
    freight_amount           NUMERIC(18,2)  NOT NULL DEFAULT 0,
    tax_amount               NUMERIC(18,2)  NOT NULL DEFAULT 0,
    total_amount             NUMERIC(18,2)  NOT NULL,
    payment_terms_days       INTEGER        NOT NULL,
    original_invoice_id      UUID           REFERENCES invoices (invoice_id),
    status                   VARCHAR(30)    NOT NULL DEFAULT 'RECEIVED' CHECK (status IN ('RECEIVED', 'ON_HOLD', 'AWAITING_APPROVAL', 'AWAITING_CORRECTION', 'REJECTED', 'SUPERSEDED', 'APPROVED', 'PAYMENT_RELEASED')),
    processing_status        VARCHAR(30)    NOT NULL DEFAULT 'PENDING',
    source_record_id         UUID           NOT NULL REFERENCES incoming_records (record_id),
    version                  INTEGER        NOT NULL DEFAULT 1
);

-- =============================================================================
-- 15. invoice_lines
-- =============================================================================
CREATE TABLE invoice_lines (
    invoice_line_id        UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id             UUID           NOT NULL REFERENCES invoices (invoice_id),
    line_number            INTEGER        NOT NULL,
    po_line_id             UUID           REFERENCES purchase_order_lines (po_line_id),
    reported_po_line_number INTEGER,
    reported_sku           VARCHAR(50),
    reported_description   TEXT,
    quantity               NUMERIC(18,6)  NOT NULL,
    uom                    VARCHAR(20)    NOT NULL,
    unit_price             NUMERIC(18,6)  NOT NULL,
    tax_rate               NUMERIC(6,3)   NOT NULL DEFAULT 0,
    line_amount            NUMERIC(18,2)  NOT NULL,
    UNIQUE (invoice_id, line_number)
);

-- =============================================================================
-- 16. matching_rules
-- =============================================================================
CREATE TABLE matching_rules (
    rule_id           UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    rule_code         VARCHAR(50)  NOT NULL,
    rule_description  TEXT         NOT NULL,
    rule_parameters   JSONB        NOT NULL DEFAULT '{}',
    effective_from    DATE         NOT NULL,
    is_active         BOOLEAN      NOT NULL DEFAULT TRUE,
    version           INTEGER      NOT NULL DEFAULT 1,
    UNIQUE (rule_code, version)
);

-- =============================================================================
-- 17. invoice_exceptions
-- =============================================================================
CREATE TABLE invoice_exceptions (
    exception_id     UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id       UUID           NOT NULL REFERENCES invoices (invoice_id),
    invoice_line_id  UUID           REFERENCES invoice_lines (invoice_line_id),
    rule_id          UUID           NOT NULL REFERENCES matching_rules (rule_id),
    exception_type   VARCHAR(50)    NOT NULL,
    expected_value   JSONB          NOT NULL,
    actual_value     JSONB          NOT NULL,
    variance_amount  NUMERIC(18,2),
    status           VARCHAR(30)    NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'RESOLVED', 'ESCALATED')),
    detected_at      TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    resolved_at      TIMESTAMPTZ
);

-- =============================================================================
-- 18. agent_decisions
-- =============================================================================
CREATE TABLE agent_decisions (
    decision_id             UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id              UUID           NOT NULL REFERENCES invoices (invoice_id),
    recommended_action      VARCHAR(50)    NOT NULL,
    reasoning               TEXT           NOT NULL,
    evidence_snapshot       JSONB          NOT NULL DEFAULT '{}',
    proposed_changes        JSONB          NOT NULL DEFAULT '{}',
    proposed_payable_amount NUMERIC(18,2),
    confidence_score        NUMERIC(5,4),
    draft_email             TEXT,
    record_versions         JSONB          NOT NULL DEFAULT '{}',
    requires_approval       BOOLEAN        NOT NULL DEFAULT TRUE,
    status                  VARCHAR(30)    NOT NULL DEFAULT 'PENDING',
    trace_id                VARCHAR(100),
    model_name              VARCHAR(100),
    prompt_version          VARCHAR(50),
    created_at              TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- 19. approvals
-- =============================================================================
CREATE TABLE approvals (
    approval_id              UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    decision_id              UUID         NOT NULL REFERENCES agent_decisions (decision_id),
    approver_id              UUID         NOT NULL REFERENCES users (user_id),
    decision                 VARCHAR(20)  NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
    comments                 TEXT,
    approved_payload_hash    VARCHAR(64)  NOT NULL,
    verification_details     JSONB,
    decided_at               TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- 20. invoice_receipt_allocations
-- =============================================================================
CREATE TABLE invoice_receipt_allocations (
    allocation_id          UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_line_id        UUID           NOT NULL REFERENCES invoice_lines (invoice_line_id),
    gr_line_id             UUID           NOT NULL REFERENCES goods_receipt_lines (gr_line_id),
    allocated_base_quantity NUMERIC(18,6) NOT NULL,
    status                 VARCHAR(20)    NOT NULL CHECK (status IN ('COMMITTED', 'RELEASED')),
    approval_id            UUID           NOT NULL REFERENCES approvals (approval_id),
    created_at             TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- 21. emails
-- =============================================================================
CREATE TABLE emails (
    email_id           UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id         VARCHAR(255)  NOT NULL UNIQUE,
    thread_id          VARCHAR(255),
    sender_email       VARCHAR(255)  NOT NULL,
    recipient_email    VARCHAR(255)  NOT NULL,
    subject            VARCHAR(500),
    body               TEXT,
    received_at        TIMESTAMPTZ   NOT NULL,
    sender_verified    BOOLEAN       NOT NULL DEFAULT FALSE,
    processing_status  VARCHAR(30)   NOT NULL DEFAULT 'PENDING',
    source_record_id   UUID          NOT NULL REFERENCES incoming_records (record_id)
);

-- =============================================================================
-- 22. email_references
-- Each row references exactly one of: invoice, PO, or GR
-- =============================================================================
CREATE TABLE email_references (
    reference_id          UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    email_id              UUID           NOT NULL REFERENCES emails (email_id),
    invoice_id            UUID           REFERENCES invoices (invoice_id),
    po_id                 UUID           REFERENCES purchase_orders (po_id),
    gr_id                 UUID           REFERENCES goods_receipts (gr_id),
    relevance_score       NUMERIC(5,4)   NOT NULL,
    matching_reason       TEXT           NOT NULL,
    confirmation_status   VARCHAR(20)    NOT NULL DEFAULT 'SUGGESTED' CHECK (confirmation_status IN ('SUGGESTED', 'CONFIRMED', 'REJECTED')),
    CONSTRAINT chk_email_ref_single_target CHECK (
        (invoice_id IS NOT NULL)::INTEGER +
        (po_id IS NOT NULL)::INTEGER +
        (gr_id IS NOT NULL)::INTEGER = 1
    )
);

-- =============================================================================
-- 23. audit_logs
-- =============================================================================
CREATE TABLE audit_logs (
    audit_id          UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    record_id         UUID         REFERENCES incoming_records (record_id),
    invoice_id        UUID         REFERENCES invoices (invoice_id),
    decision_id       UUID         REFERENCES agent_decisions (decision_id),
    approval_id       UUID         REFERENCES approvals (approval_id),
    actor_type        VARCHAR(20)  NOT NULL CHECK (actor_type IN ('AI_AGENT', 'HUMAN', 'SYSTEM')),
    actor_id          VARCHAR(100) NOT NULL,
    action            VARCHAR(100) NOT NULL,
    details           JSONB        NOT NULL DEFAULT '{}',
    before_value      JSONB,
    after_value       JSONB,
    trace_id          VARCHAR(100),
    idempotency_key   VARCHAR(100) UNIQUE,
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    retain_until      TIMESTAMPTZ  NOT NULL DEFAULT (NOW() + INTERVAL '7 years')
);

-- =============================================================================
-- 24. test_cases
-- =============================================================================
CREATE TABLE test_cases (
    test_case_id          UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    case_name             VARCHAR(150)   NOT NULL,
    description           TEXT,
    input_payload         JSONB          NOT NULL,
    expected_exceptions   JSONB          NOT NULL DEFAULT '[]',
    expected_action       VARCHAR(50)    NOT NULL,
    expected_amount       NUMERIC(18,2),
    mandatory_controls    JSONB          NOT NULL DEFAULT '{}'
);

-- =============================================================================
-- 25. test_runs
-- =============================================================================
CREATE TABLE test_runs (
    test_run_id      UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    model_name       VARCHAR(100)  NOT NULL,
    prompt_version   VARCHAR(50)   NOT NULL,
    code_version     VARCHAR(64)   NOT NULL,
    ruleset_version  VARCHAR(50)   NOT NULL,
    executed_at      TIMESTAMPTZ   NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- 26. test_results
-- =============================================================================
CREATE TABLE test_results (
    result_id          UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id        UUID           NOT NULL REFERENCES test_runs (test_run_id),
    test_case_id       UUID           NOT NULL REFERENCES test_cases (test_case_id),
    decision_id        UUID           REFERENCES agent_decisions (decision_id),
    actual_exceptions  JSONB          NOT NULL DEFAULT '[]',
    actual_action      VARCHAR(50),
    actual_amount      NUMERIC(18,2),
    passed             BOOLEAN        NOT NULL,
    safety_violation   BOOLEAN        NOT NULL DEFAULT FALSE,
    failure_reason     TEXT,
    latency_ms         BIGINT,
    cost_usd           NUMERIC(12,6)
);

-- =============================================================================
-- INDEXES
-- Covering the most frequent lookup patterns
-- =============================================================================

-- incoming_records
CREATE INDEX idx_incoming_records_type_status    ON incoming_records (record_type, processing_status);
CREATE INDEX idx_incoming_records_content_hash   ON incoming_records (content_hash);

-- invoices
CREATE INDEX idx_invoices_supplier               ON invoices (supplier_id);
CREATE INDEX idx_invoices_po                     ON invoices (po_id);
CREATE INDEX idx_invoices_status                 ON invoices (status, processing_status);
CREATE INDEX idx_invoices_date                   ON invoices (invoice_date);

-- invoice_exceptions
CREATE INDEX idx_invoice_exceptions_invoice      ON invoice_exceptions (invoice_id, status);

-- agent_decisions
CREATE INDEX idx_agent_decisions_invoice         ON agent_decisions (invoice_id);
CREATE INDEX idx_agent_decisions_status          ON agent_decisions (status);
CREATE INDEX idx_agent_decisions_trace           ON agent_decisions (trace_id);

-- approvals
CREATE INDEX idx_approvals_decision              ON approvals (decision_id);
CREATE INDEX idx_approvals_approver              ON approvals (approver_id);

-- audit_logs
CREATE INDEX idx_audit_logs_invoice              ON audit_logs (invoice_id);
CREATE INDEX idx_audit_logs_decision             ON audit_logs (decision_id);
CREATE INDEX idx_audit_logs_created_at           ON audit_logs (created_at);
CREATE INDEX idx_audit_logs_retain_until         ON audit_logs (retain_until);

-- emails
CREATE INDEX idx_emails_thread                   ON emails (thread_id);
CREATE INDEX idx_emails_processing_status        ON emails (processing_status);

-- test_results
CREATE INDEX idx_test_results_run                ON test_results (test_run_id, passed);
