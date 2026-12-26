-- One active CR and one active FR election may exist for a branch, admission
-- batch, and academic year. Semester is deliberately not part of this key:
-- an election in either semester consumes the cohort's slot. CANCELLED rows
-- remain as audit history but intentionally release that slot.
--
-- The migration runner owns the surrounding transaction and migration ledger.
-- If historic records already violate this invariant, PostgreSQL stops here
-- without changing any data so the records can be reviewed through the
-- authorized workflow before this protection is enabled.
CREATE UNIQUE INDEX IF NOT EXISTS uq_elections_branch_admission_academic_representative
    ON elections (branch_id, admission_year, academic_year, election_type)
    WHERE election_type IN ('CR', 'FR')
      AND status <> 'CANCELLED';
