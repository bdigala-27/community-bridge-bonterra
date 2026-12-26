CREATE TABLE nonprofits (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0)
) STRICT;

CREATE TABLE staff (
    org_id TEXT NOT NULL REFERENCES nonprofits(id),
    id TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('worker', 'manager', 'finance')),
    PRIMARY KEY (org_id, id)
) STRICT;

CREATE TABLE participants (
    org_id TEXT NOT NULL REFERENCES nonprofits(id),
    id TEXT NOT NULL,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    PRIMARY KEY (org_id, id)
) STRICT;

CREATE TABLE funds (
    org_id TEXT NOT NULL REFERENCES nonprofits(id),
    id TEXT NOT NULL,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    allocation_cents INTEGER NOT NULL CHECK (allocation_cents BETWEEN 1 AND 1000000000000),
    PRIMARY KEY (org_id, id)
) STRICT;

CREATE TABLE requests (
    org_id TEXT NOT NULL REFERENCES nonprofits(id),
    id TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    fund_id TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (length(purpose) BETWEEN 1 AND 500 AND length(trim(purpose)) > 0),
    amount_cents INTEGER NOT NULL CHECK (amount_cents BETWEEN 1 AND 1000000000000),
    status TEXT NOT NULL CHECK (status IN ('Pending', 'Approved', 'Rejected', 'Paid')),
    client_key TEXT NOT NULL CHECK (length(client_key) BETWEEN 1 AND 64),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    paid_by TEXT,
    paid_at TEXT,
    PRIMARY KEY (org_id, id),
    UNIQUE (org_id, created_by, client_key),
    FOREIGN KEY (org_id, participant_id) REFERENCES participants(org_id, id),
    FOREIGN KEY (org_id, fund_id) REFERENCES funds(org_id, id),
    FOREIGN KEY (org_id, created_by) REFERENCES staff(org_id, id),
    FOREIGN KEY (org_id, decided_by) REFERENCES staff(org_id, id),
    FOREIGN KEY (org_id, paid_by) REFERENCES staff(org_id, id),
    CHECK (
        (status = 'Pending'  AND decided_by IS NULL     AND decided_at IS NULL     AND paid_by IS NULL     AND paid_at IS NULL) OR
        (status = 'Approved' AND decided_by IS NOT NULL AND decided_at IS NOT NULL AND paid_by IS NULL     AND paid_at IS NULL) OR
        (status = 'Rejected' AND decided_by IS NOT NULL AND decided_at IS NOT NULL AND paid_by IS NULL     AND paid_at IS NULL) OR
        (status = 'Paid'     AND decided_by IS NOT NULL AND decided_at IS NOT NULL AND paid_by IS NOT NULL AND paid_at IS NOT NULL)
    )
) STRICT;

CREATE INDEX idx_requests_org_fund_status ON requests (org_id, fund_id, status);
