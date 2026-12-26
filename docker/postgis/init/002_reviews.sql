-- Run as migration owner. Give the app only SELECT and INSERT on audit tables.
CREATE TABLE IF NOT EXISTS pogeo.proposals (
    id uuid PRIMARY KEY,
    issuer text NOT NULL,
    tenant text NOT NULL,
    author text NOT NULL,
    submitted_at timestamptz NOT NULL DEFAULT now(),
    payload jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS pogeo.decisions (
    proposal_id uuid PRIMARY KEY REFERENCES pogeo.proposals(id),
    reviewer text NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT now(),
    decision text NOT NULL CHECK (decision IN ('approve', 'reject')),
    reason text NOT NULL,
    digest text NOT NULL
);
CREATE TABLE IF NOT EXISTS pogeo.cache_revision (
    singleton boolean PRIMARY KEY CHECK (singleton),
    version bigint NOT NULL DEFAULT 0
);
INSERT INTO pogeo.cache_revision (singleton) VALUES (true) ON CONFLICT DO NOTHING;
