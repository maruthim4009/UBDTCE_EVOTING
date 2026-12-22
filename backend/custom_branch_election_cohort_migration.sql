-- Custom branch elections now use the same admission year, academic year,
-- and semester selection as CR and FR elections. Existing branch-wide custom
-- election records remain readable; NOT VALID checks do not retroactively
-- reject them, but do protect every new or updated CUSTOM election.

ALTER TABLE elections
    DROP CONSTRAINT IF EXISTS elections_custom_branch_check;

ALTER TABLE elections
    ADD CONSTRAINT elections_custom_branch_check
    CHECK (
        election_type <> 'CUSTOM'
        OR (
            branch_id IS NOT NULL
            AND admission_year IS NOT NULL
            AND academic_year IS NOT NULL
            AND semester IS NOT NULL
            AND duration_minutes IS NOT NULL
        )
    ) NOT VALID;
