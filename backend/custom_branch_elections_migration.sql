-- Add the branch-wide custom election category without altering historic
-- ballots, voter participation, or existing election records. The migration
-- runner owns the transaction and migration ledger entry for this file.

ALTER TABLE elections
    DROP CONSTRAINT IF EXISTS elections_election_type_check;

ALTER TABLE elections
    ADD CONSTRAINT elections_election_type_check
    CHECK (election_type IN (
        'CR', 'FR', 'CUSTOM', 'PRESIDENT', 'JOINT_SECRETARY', 'TECHNICAL',
        'VICE_PRESIDENT', 'CULTURAL', 'SPORTS', 'OTHER'
    )) NOT VALID;

-- Custom ballots are always owned by one HOD branch and have a finite voting
-- duration. Existing rows remain valid because the condition applies only to
-- the new CUSTOM category.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'elections'::regclass
          AND conname = 'elections_custom_branch_check'
    ) THEN
        ALTER TABLE elections
            ADD CONSTRAINT elections_custom_branch_check
            CHECK (
                election_type <> 'CUSTOM'
                OR (branch_id IS NOT NULL AND duration_minutes IS NOT NULL)
            ) NOT VALID;
    END IF;
END $$;

-- Supports the once-per-branch, once-per-academic-year CR/FR guard. The
-- application also serializes this check with an advisory transaction lock so
-- concurrent creation requests cannot bypass it.
CREATE INDEX IF NOT EXISTS idx_elections_branch_representative_academic_year
    ON elections (branch_id, election_type, academic_year, id)
    WHERE election_type IN ('CR', 'FR');
