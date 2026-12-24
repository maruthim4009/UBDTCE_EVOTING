-- Persist the Principal's second-level election workflow without rewriting
-- any existing election, ballot, participation, or account record.  The
-- migration runner owns the transaction and migration ledger entry.

ALTER TABLE audit_events
    DROP CONSTRAINT IF EXISTS audit_events_election_id_fkey;

ALTER TABLE audit_events
    ADD CONSTRAINT audit_events_election_id_fkey
    FOREIGN KEY (election_id) REFERENCES elections(id) ON DELETE SET NULL;

-- College candidates retain their elected CR/FR symbol in a distinct field.
-- The existing unique index on candidates.symbol_key remains in force for
-- direct HOD candidate registration, while candidates from different
-- branches can still display the same legitimate source symbol.
ALTER TABLE candidates
    ADD COLUMN IF NOT EXISTS preserved_symbol_key VARCHAR(32);

ALTER TABLE candidates
    DROP CONSTRAINT IF EXISTS candidates_preserved_symbol_key_check;

ALTER TABLE candidates
    ADD CONSTRAINT candidates_preserved_symbol_key_check
    CHECK (
        preserved_symbol_key IS NULL OR preserved_symbol_key IN (
            'book', 'compass', 'gear', 'lamp', 'leaf',
            'pen', 'shield', 'star', 'torch', 'tree'
        )
    ) NOT VALID;

CREATE TABLE IF NOT EXISTS college_election_representative_selections (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    election_id BIGINT NOT NULL REFERENCES elections(id) ON DELETE CASCADE,
    student_id BIGINT NOT NULL REFERENCES students(id),
    source_election_id BIGINT NOT NULL REFERENCES elections(id),
    source_candidate_id BIGINT NOT NULL,
    selected_by BIGINT NOT NULL REFERENCES accounts(id),
    selected_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (election_id, student_id),
    UNIQUE (election_id, source_candidate_id),
    FOREIGN KEY (source_candidate_id, source_election_id)
        REFERENCES candidates(id, election_id)
);

CREATE INDEX IF NOT EXISTS idx_college_election_selection
    ON college_election_representative_selections (election_id, student_id);

CREATE TABLE IF NOT EXISTS election_official_winners (
    election_id BIGINT NOT NULL REFERENCES elections(id) ON DELETE CASCADE,
    candidate_id BIGINT NOT NULL,
    vote_count INTEGER NOT NULL CHECK (vote_count >= 0),
    vote_percentage NUMERIC(7, 2) NOT NULL CHECK (vote_percentage >= 0 AND vote_percentage <= 100),
    winner_status VARCHAR(12) NOT NULL CHECK (winner_status IN ('WINNER', 'TIED')),
    declared_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (election_id, candidate_id),
    FOREIGN KEY (candidate_id, election_id)
        REFERENCES candidates(id, election_id)
);

CREATE INDEX IF NOT EXISTS idx_election_official_winners_election
    ON election_official_winners (election_id, candidate_id);
