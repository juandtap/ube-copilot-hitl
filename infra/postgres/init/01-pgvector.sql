CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS handoff_tickets (
    ticket_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    phone_normalized TEXT NOT NULL,
    program_id TEXT,
    confidence_score DOUBLE PRECISION,
    status TEXT NOT NULL CHECK (status IN ('draft', 'open', 'resolved')),
    send_mode TEXT NOT NULL CHECK (send_mode IN ('OFF', 'SHADOW', 'LIVE')),
    reason TEXT NOT NULL,
    summary_3_lines JSONB NOT NULL DEFAULT '[]'::jsonb,
    draft_reply TEXT NOT NULL,
    lead_messages JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_handoff_tickets_status ON handoff_tickets(status);
CREATE INDEX IF NOT EXISTS idx_handoff_tickets_thread ON handoff_tickets(thread_id);

CREATE TABLE IF NOT EXISTS curation_queue (
    item_id TEXT PRIMARY KEY,
    ticket_id TEXT,
    thread_id TEXT NOT NULL,
    program_id TEXT,
    question TEXT NOT NULL,
    original_draft TEXT NOT NULL DEFAULT '',
    proposed_answer TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    created_at TIMESTAMPTZ NOT NULL,
    reviewed_at TIMESTAMPTZ,
    reviewer_notes TEXT
);
CREATE INDEX IF NOT EXISTS idx_curation_queue_status ON curation_queue(status);

CREATE TABLE IF NOT EXISTS approved_faqs (
    faq_id TEXT PRIMARY KEY,
    curation_item_id TEXT UNIQUE,
    program_id TEXT,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL
);
