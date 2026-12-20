-- =============================================================================
-- 002: invoice matching, exception agent and human approval (Phase 2)
--
-- Code runs every deterministic check (3-way match, units, tolerance, freight,
-- master data). The agent runs only when a check fails, and only proposes.
-- A person approves or rejects every proposal, including clean 3-way matches.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- invoices: match state, outcome of approval, hold and routing
-- processing_status (free text): PENDING -> MATCHING -> AGENT_RUNNING -> DONE,
--   or WAITING (re-matched when the PO, a goods receipt or an email for it arrives),
--   or FAILED.
-- -----------------------------------------------------------------------------
ALTER TABLE invoices ADD COLUMN match_status   VARCHAR(30)
    CHECK (match_status IN ('CLEAN', 'EXCEPTIONS', 'AWAITING_RECEIPT'));
ALTER TABLE invoices ADD COLUMN match_result   JSONB;
ALTER TABLE invoices ADD COLUMN matched_at     TIMESTAMPTZ;
ALTER TABLE invoices ADD COLUMN approved_amount NUMERIC(18,2);
ALTER TABLE invoices ADD COLUMN hold_reason    TEXT;
ALTER TABLE invoices ADD COLUMN routed_to      VARCHAR(30)
    CHECK (routed_to IN ('BUYER', 'SUPPLIER_MASTER'));
ALTER TABLE invoices ADD COLUMN agent_note     TEXT;   -- a reviewer's note for the next agent run
ALTER TABLE invoices ADD COLUMN trace_id       VARCHAR(100);
ALTER TABLE invoices ADD COLUMN process_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE invoices ADD COLUMN created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE invoices ADD COLUMN updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW();

CREATE INDEX IF NOT EXISTS idx_invoices_processing ON invoices (processing_status);
CREATE INDEX IF NOT EXISTS idx_invoices_status     ON invoices (status);
CREATE INDEX IF NOT EXISTS idx_invoices_po         ON invoices (po_id);

CREATE TRIGGER trg_invoices_updated_at
    BEFORE UPDATE ON invoices
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- -----------------------------------------------------------------------------
-- invoice_exceptions: checks that are not ERP matching rules (arithmetic, master
-- data, units) have no rule_id; check_code names the check instead.
-- -----------------------------------------------------------------------------
ALTER TABLE invoice_exceptions ALTER COLUMN rule_id DROP NOT NULL;
ALTER TABLE invoice_exceptions ADD COLUMN check_code VARCHAR(50);
ALTER TABLE invoice_exceptions ADD COLUMN message    TEXT;
CREATE INDEX IF NOT EXISTS idx_invoice_exceptions_invoice ON invoice_exceptions (invoice_id, status);

-- -----------------------------------------------------------------------------
-- agent_decisions: one proposal per match run. decided_by CODE for a clean
-- 3-way match, AGENT otherwise. review_label is what the reviewer sees.
-- status: PENDING, APPROVED, REJECTED, SUPERSEDED
-- -----------------------------------------------------------------------------
ALTER TABLE agent_decisions ADD COLUMN decided_by        VARCHAR(10) NOT NULL DEFAULT 'AGENT'
    CHECK (decided_by IN ('CODE', 'AGENT'));
ALTER TABLE agent_decisions ADD COLUMN review_label      VARCHAR(30)
    CHECK (review_label IN ('THREE_WAY_MATCH', 'RECOMMENDED', 'NEEDS_PERSON'));
ALTER TABLE agent_decisions ADD COLUMN amount_basis      VARCHAR(40);
ALTER TABLE agent_decisions ADD COLUMN validation        JSONB NOT NULL DEFAULT '{}';
ALTER TABLE agent_decisions ADD COLUMN payload_hash      VARCHAR(64);
ALTER TABLE agent_decisions ADD COLUMN match_fingerprint VARCHAR(64);
ALTER TABLE agent_decisions ADD COLUMN input_tokens      INTEGER;
ALTER TABLE agent_decisions ADD COLUMN output_tokens     INTEGER;
ALTER TABLE agent_decisions ADD COLUMN cost_usd          NUMERIC(12,6);
ALTER TABLE agent_decisions ADD COLUMN latency_ms        INTEGER;
ALTER TABLE agent_decisions ADD COLUMN tool_calls        INTEGER;
CREATE INDEX IF NOT EXISTS idx_agent_decisions_invoice ON agent_decisions (invoice_id, created_at);

-- -----------------------------------------------------------------------------
-- approvals: the approver is the name typed in the top-right of the screens.
-- There is no login in this demo, so approver_id (a users row) is optional.
-- -----------------------------------------------------------------------------
ALTER TABLE approvals ALTER COLUMN approver_id DROP NOT NULL;
ALTER TABLE approvals ADD COLUMN approver_name VARCHAR(150);

-- -----------------------------------------------------------------------------
-- emails: outbound mail drafted by the agent and sent by a person. It is stored
-- and shown on the case; nothing leaves the machine in this demo.
-- -----------------------------------------------------------------------------
ALTER TABLE emails ADD COLUMN direction   VARCHAR(10) NOT NULL DEFAULT 'INBOUND'
    CHECK (direction IN ('INBOUND', 'OUTBOUND'));
ALTER TABLE emails ALTER COLUMN source_record_id DROP NOT NULL;
ALTER TABLE emails ADD COLUMN invoice_id  UUID REFERENCES invoices (invoice_id);
ALTER TABLE emails ADD COLUMN decision_id UUID REFERENCES agent_decisions (decision_id);
ALTER TABLE emails ADD COLUMN sent_by     VARCHAR(150);
CREATE INDEX IF NOT EXISTS idx_emails_invoice ON emails (invoice_id);

-- -----------------------------------------------------------------------------
-- invoice_actions: every reviewer action on a case (approve and reject also
-- have an approvals row). Kept seven years like the audit log.
-- -----------------------------------------------------------------------------
CREATE TABLE invoice_actions (
    action_id    UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id   UUID          NOT NULL REFERENCES invoices (invoice_id),
    decision_id  UUID          REFERENCES agent_decisions (decision_id),
    action       VARCHAR(30)   NOT NULL CHECK (action IN (
        'APPROVE', 'REJECT', 'SEND_EMAIL', 'ROUTE', 'HOLD', 'ASK_AGENT_AGAIN')),
    actor_name   VARCHAR(150)  NOT NULL,
    note         TEXT          NOT NULL,
    details      JSONB         NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
    retain_until TIMESTAMPTZ   NOT NULL DEFAULT (NOW() + INTERVAL '7 years')
);
CREATE INDEX IF NOT EXISTS idx_invoice_actions_invoice ON invoice_actions (invoice_id, created_at);

-- Invoices stored before this migration get matched by the worker.
UPDATE invoices SET processing_status = 'PENDING' WHERE processing_status IS NULL OR processing_status = '';
