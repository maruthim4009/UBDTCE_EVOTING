"""Opt-in PostgreSQL voting transaction tests for an empty disposable DB.

These tests never read the application's configured database. They run only
when an operator explicitly supplies ``TEST_DATABASE_URL``. The target must
be empty and named ``*_test`` or ``*_tests``; the suite never drops,
truncates, or reuses tables.
"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import os
import re
import smtplib
import sys
import unittest
from unittest.mock import patch

import psycopg


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import (
    app,
    limiter,
    process_pending_activation_emails,
    write_election_official_winners,
)


class PostgreSQLVotingIntegrationTests(unittest.TestCase):
    """Exercise actual transaction atomicity only on an explicit fresh test DB."""

    @classmethod
    def setUpClass(cls):
        cls.conninfo = os.getenv("TEST_DATABASE_URL")
        if not cls.conninfo:
            raise unittest.SkipTest("TEST_DATABASE_URL is not configured for a disposable PostgreSQL test database.")

        with psycopg.connect(cls.conninfo, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database(), to_regclass('public.accounts');")
                database_name, accounts_table = cur.fetchone()
                if not re.fullmatch(r"[A-Za-z0-9_]*(?:_test|_tests)", database_name):
                    raise RuntimeError(
                        "Refusing integration tests: database name must end in _test or _tests."
                    )
                if accounts_table is not None:
                    raise RuntimeError(
                        "Refusing integration tests: target database is not empty. Create a fresh disposable database."
                    )
                cur.execute((BACKEND_DIR / "schema.sql").read_text(encoding="utf-8"))

        app.config.update(
            TESTING=True,
            SECRET_KEY="postgres-integration-test-secret",
        )
        # The suite deliberately submits more than one synthetic request from
        # one test client. Rate limits protect the live HTTP service, not a
        # private database transaction test, and would make its outcome order
        # dependent.
        cls.rate_limiter_enabled = limiter.enabled
        limiter.enabled = False
        limiter.reset()
        cls.get_connection_patch = patch(
            "app.get_db_connection", side_effect=lambda: psycopg.connect(cls.conninfo)
        )
        cls.get_connection_patch.start()
        cls.fixture_number = 0

    @classmethod
    def tearDownClass(cls):
        cls.get_connection_patch.stop()
        limiter.reset()
        limiter.enabled = cls.rate_limiter_enabled

    @classmethod
    def _new_vote_fixture(cls):
        """Create synthetic rows for one test; no real identity or email is used."""
        cls.fixture_number += 1
        number = cls.fixture_number
        with psycopg.connect(cls.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO branches (name, code) VALUES (%s, %s) RETURNING id;",
                    (f"Synthetic Branch {number}", f"T{number:03d}"),
                )
                branch_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO accounts (email, role, full_name)
                    VALUES (%s, 'PRINCIPAL', 'Synthetic Principal') RETURNING id;
                    """,
                    (f"principal-{number}@example.test",),
                )
                principal_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO accounts (email, role, full_name)
                    VALUES (%s, 'STUDENT', 'Synthetic Student') RETURNING id;
                    """,
                    (f"student-{number}@example.test",),
                )
                account_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO students (
                        account_id, usn, full_name, branch_id, semester,
                        admission_year, academic_year
                    ) VALUES (%s, %s, 'Synthetic Student', %s, 4, 2025, 2026)
                    RETURNING id;
                    """,
                    (account_id, f"4UB25TS{number:03d}", branch_id),
                )
                student_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO elections (
                        title, election_type, branch_id, admission_year,
                        academic_year, semester, duration_minutes, opens_at,
                        closes_at, status, created_by
                    ) VALUES (
                        %s, 'CR', %s, 2025, 2026, 4, 30,
                        CURRENT_TIMESTAMP - INTERVAL '1 minute',
                        CURRENT_TIMESTAMP + INTERVAL '30 minutes', 'OPEN', %s
                    ) RETURNING id;
                    """,
                    (f"Synthetic vote {number}", branch_id, principal_id),
                )
                election_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO voter_eligibility (election_id, student_id) VALUES (%s, %s);",
                    (election_id, student_id),
                )
                cur.execute(
                    """
                    INSERT INTO candidates (
                        election_id, student_id, symbol_key, is_approved, review_status
                    ) VALUES (%s, %s, 'book', TRUE, 'APPROVED') RETURNING id;
                    """,
                    (election_id, student_id),
                )
                candidate_id = cur.fetchone()[0]
        return account_id, election_id, candidate_id

    @staticmethod
    def _student_client(account_id):
        client = app.test_client()
        with client.session_transaction() as session_data:
            session_data["account_id"] = account_id
            session_data["role"] = "STUDENT"
        return client

    @staticmethod
    def _hod_client(account_id):
        client = app.test_client()
        with client.session_transaction() as session_data:
            session_data["account_id"] = account_id
            session_data["role"] = "HOD"
        return client

    @staticmethod
    def _principal_client(account_id):
        client = app.test_client()
        with client.session_transaction() as session_data:
            session_data["account_id"] = account_id
            session_data["role"] = "PRINCIPAL"
        return client

    @classmethod
    def _new_hod_fixture(cls):
        cls.fixture_number += 1
        number = cls.fixture_number
        with psycopg.connect(cls.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO branches (name, code) VALUES (%s, %s) RETURNING id;",
                    (f"Activation Branch {number}", f"A{number:03d}"),
                )
                branch_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO accounts (email, role, full_name)
                    VALUES (%s, 'HOD', 'Synthetic HOD') RETURNING id;
                    """,
                    (f"hod-activation-{number}@example.test",),
                )
                hod_account_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO hod_assignments (account_id, branch_id) VALUES (%s, %s);",
                    (hod_account_id, branch_id),
                )
        return hod_account_id, branch_id, number

    @classmethod
    def _new_hod_election_fixture(cls):
        """Create one HOD and active students for CR/FR cohort test cases."""
        cls.fixture_number += 1
        number = cls.fixture_number
        cohorts = (
            (2022, 2048, 8),
            (2024, 2024, 1), (2024, 2024, 2),
            (2023, 2025, 5), (2023, 2025, 6),
            (2023, 2026, 7), (2023, 2026, 8),
            (2024, 2026, 5), (2025, 2026, 3),
            (2022, 2027, 1), (2022, 2027, 2),
            (2022, 2028, 1), (2022, 2028, 2),
            (2022, 2029, 1), (2022, 2029, 2),
            (2022, 2030, 1), (2022, 2030, 2),
            (2022, 2031, 1), (2022, 2031, 2),
            (2022, 2032, 1), (2022, 2032, 2),
        )
        with psycopg.connect(cls.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO branches (name, code) VALUES (%s, %s) RETURNING id;",
                    (f"HOD election Branch {number}", f"H{number:03d}"),
                )
                branch_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO accounts (email, role, full_name)
                    VALUES (%s, 'HOD', 'Election HOD') RETURNING id;
                    """,
                    (f"hod-election-{number}@example.test",),
                )
                hod_account_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO hod_assignments (account_id, branch_id) VALUES (%s, %s);",
                    (hod_account_id, branch_id),
                )
                for index, (admission_year, academic_year, semester) in enumerate(cohorts, start=1):
                    cur.execute(
                        """
                        INSERT INTO accounts (email, role, full_name)
                        VALUES (%s, 'STUDENT', %s) RETURNING id;
                        """,
                        (
                            f"hod-election-student-{number}-{index}@example.test",
                            f"Election student {index}",
                        ),
                    )
                    account_id = cur.fetchone()[0]
                    cur.execute(
                        """
                        INSERT INTO students (
                            account_id, usn, full_name, branch_id, semester,
                            admission_year, academic_year
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s);
                        """,
                        (
                            account_id,
                            f"4UB{admission_year % 100:02d}HE{number:03d}{index:02d}",
                            f"Election student {index}",
                            branch_id,
                            semester,
                            admission_year,
                            academic_year,
                        ),
                    )
        return hod_account_id, branch_id

    def test_hod_cr_fr_elections_are_unique_per_admission_batch_and_academic_year(self):
        """Either semester may create a CR/FR election, but never both."""
        hod_account_id, _branch_id = self._new_hod_election_fixture()
        client = self._hod_client(hod_account_id)
        headers = {"X-Requested-With": "XMLHttpRequest"}
        sequence = 0

        def request_payload(election_type, admission_year, academic_year, semester):
            nonlocal sequence
            sequence += 1
            return {
                "title": (
                    f"{election_type} {admission_year}-{academic_year} "
                    f"semester {semester} #{sequence}"
                ),
                "description": "Synthetic cohort election test.",
                "election_type": election_type,
                "admission_year": admission_year,
                "academic_year": academic_year,
                "semester": semester,
                "duration_minutes": 30,
            }

        def create(election_type, admission_year, academic_year, semester):
            response = client.post(
                "/api/hod/elections",
                headers=headers,
                json=request_payload(election_type, admission_year, academic_year, semester),
            )
            self.assertEqual(response.status_code, 201, response.get_json())
            return response.get_json()["election"]["id"]

        def blocked(election_type, admission_year, academic_year, semester):
            response = client.post(
                "/api/hod/elections",
                headers=headers,
                json=request_payload(election_type, admission_year, academic_year, semester),
            )
            self.assertEqual(response.status_code, 409, response.get_json())
            self.assertIn("admission batch and academic year", response.get_json()["message"])

        # First-year CR and FR are independent, while their opposite semester
        # is blocked for that same admission batch and academic year.
        create("CR", 2024, 2024, 1)
        blocked("CR", 2024, 2024, 2)
        create("FR", 2024, 2024, 2)
        blocked("FR", 2024, 2024, 1)

        # The same batch receives a new pair of slots in each academic year.
        create("CR", 2023, 2025, 5)
        blocked("CR", 2023, 2025, 6)
        create("CR", 2023, 2026, 7)
        blocked("CR", 2023, 2026, 8)

        # Other admission batches in the same academic year remain independent.
        create("CR", 2024, 2026, 5)
        create("CR", 2025, 2026, 3)

        # FR does not reserve the CR slot for an otherwise identical cohort.
        create("FR", 2022, 2031, 1)
        create("CR", 2022, 2031, 2)

        available = client.get(
            "/api/hod/elections/availability?election_type=FR&admission_year=2023&academic_year=2025",
            headers=headers,
        )
        self.assertEqual(available.status_code, 200)
        self.assertTrue(available.get_json()["available"])
        unavailable = client.get(
            "/api/hod/elections/availability?election_type=CR&admission_year=2023&academic_year=2025",
            headers=headers,
        )
        self.assertEqual(unavailable.status_code, 200)
        self.assertFalse(unavailable.get_json()["available"])

        # SCHEDULED is the application's persisted equivalent of the UI's
        # published state; all non-cancelled persisted states consume a slot.
        for academic_year, status in zip(
            range(2027, 2031), ("DRAFT", "SCHEDULED", "OPEN", "CLOSED")
        ):
            election_id = create("FR", 2022, academic_year, 1)
            with psycopg.connect(self.conninfo) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE elections SET status = %s WHERE id = %s;",
                        (status, election_id),
                    )
            blocked("FR", 2022, academic_year, 2)

        # The advisory lock and partial unique index together guarantee that
        # simultaneous requests cannot consume one CR cohort slot twice.
        def concurrent_create(semester):
            thread_client = self._hod_client(hod_account_id)
            return thread_client.post(
                "/api/hod/elections",
                headers=headers,
                json=request_payload("CR", 2022, 2032, semester),
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(concurrent_create, (1, 2)))
        self.assertEqual(sorted(statuses), [201, 409])

    def test_hod_custom_elections_accept_full_valid_cohort_range_and_are_independent(self):
        """Custom elections are reusable drafts, unlike the CR/FR cohort slots."""
        hod_account_id, _branch_id = self._new_hod_election_fixture()
        client = self._hod_client(hod_account_id)
        headers = {"X-Requested-With": "XMLHttpRequest"}

        payload = {
            "description": "Custom election without representative restrictions.",
            "election_type": "CUSTOM",
            "admission_year": 2022,
            "academic_year": 2048,
            "semester": 8,
            "duration_minutes": 30,
        }

        for number in (1, 2):
            response = client.post(
                "/api/hod/elections",
                headers=headers,
                json={**payload, "title": f"Custom cohort election {number}"},
            )
            self.assertEqual(response.status_code, 201, response.get_json())
            election = response.get_json()["election"]
            self.assertEqual(election["status"], "DRAFT")
            self.assertEqual(election["admission_year"], 2022)
            self.assertEqual(election["academic_year"], 2048)
            self.assertEqual(election["semester"], 8)
            with psycopg.connect(self.conninfo) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT status FROM elections WHERE id = %s;",
                        (election["id"],),
                    )
                    self.assertEqual(cur.fetchone()[0], "DRAFT")

    def test_hod_dashboard_returns_live_branch_scoped_aggregate_counts(self):
        """Overview numbers use current branch records and no student details."""
        hod_account_id, branch_id = self._new_hod_election_fixture()

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM students WHERE branch_id = %s;",
                    (branch_id,),
                )
                total_students = cur.fetchone()[0]

                def add_election(title, status, close_interval):
                    cur.execute(
                        """
                        INSERT INTO elections (
                            title, election_type, branch_id, admission_year,
                            academic_year, semester, duration_minutes, opens_at,
                            closes_at, status, created_by
                        ) VALUES (
                            %s, 'CUSTOM', %s, 2024, 2024, 1, 30,
                            CURRENT_TIMESTAMP - INTERVAL '10 minutes',
                            CURRENT_TIMESTAMP + %s::interval, %s, %s
                        ) RETURNING id;
                        """,
                        (title, branch_id, close_interval, status, hod_account_id),
                    )
                    return cur.fetchone()[0]

                add_election(
                    "Synthetic active HOD overview election",
                    "OPEN",
                    "10 minutes",
                )
                add_election(
                    "Synthetic completed HOD overview election",
                    "CLOSED",
                    "-5 minutes",
                )
                expired_election_id = add_election(
                    "Synthetic elapsed HOD overview election",
                    "OPEN",
                    "-1 minute",
                )

        response = self._hod_client(hod_account_id).get(
            "/api/hod/dashboard",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        dashboard = response.get_json()
        self.assertEqual(
            dashboard["statistics"],
            {
                "total_students": total_students,
                "active_elections": 1,
                "completed_elections": 2,
            },
        )
        self.assertNotIn("students", dashboard)
        self.assertNotIn("ballots", dashboard)

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT status FROM elections WHERE id = %s;",
                    (expired_election_id,),
                )
                self.assertEqual(cur.fetchone()[0], "CLOSED")

    def test_hod_results_return_scoped_counts_winners_ties_and_zero_vote_outcomes(self):
        """HOD result aggregates remain election-scoped and reveal no voter identity."""
        hod_account_id, branch_id = self._new_hod_election_fixture()

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM students WHERE branch_id = %s ORDER BY id LIMIT 5;",
                    (branch_id,),
                )
                student_ids = [row[0] for row in cur.fetchall()]
                self.assertEqual(len(student_ids), 5)

                def create_result_election(title, votes, status="CLOSED"):
                    cur.execute(
                        """
                        INSERT INTO elections (
                            title, description, election_type, branch_id,
                            admission_year, academic_year, semester,
                            duration_minutes, opens_at, closes_at, status, created_by
                        ) VALUES (
                            %s, 'Synthetic final tally', 'CUSTOM', %s,
                            2024, 2024, 1, 30,
                            CURRENT_TIMESTAMP - INTERVAL '2 hours',
                            CURRENT_TIMESTAMP - INTERVAL '1 hour', %s, %s
                        ) RETURNING id;
                        """,
                        (title, branch_id, status, hod_account_id),
                    )
                    election_id = cur.fetchone()[0]
                    candidate_ids = []
                    for student_id, symbol_key in zip(
                        student_ids[:2], ("book", "compass")
                    ):
                        cur.execute(
                            """
                            INSERT INTO candidates (
                                election_id, student_id, symbol_key, is_approved, review_status
                            ) VALUES (%s, %s, %s, TRUE, 'APPROVED')
                            RETURNING id;
                            """,
                            (election_id, student_id, symbol_key),
                        )
                        candidate_ids.append(cur.fetchone()[0])
                    for student_id in student_ids[:3]:
                        cur.execute(
                            "INSERT INTO voter_eligibility (election_id, student_id) VALUES (%s, %s);",
                            (election_id, student_id),
                        )
                    for student_id in student_ids[:sum(votes)]:
                        cur.execute(
                            "INSERT INTO voter_participation (election_id, student_id) VALUES (%s, %s);",
                            (election_id, student_id),
                        )
                    for candidate_id, vote_count in zip(candidate_ids, votes):
                        for _ in range(vote_count):
                            cur.execute(
                                "INSERT INTO ballots (election_id, candidate_id) VALUES (%s, %s);",
                                (election_id, candidate_id),
                            )
                    if status == "CLOSED":
                        write_election_official_winners(cur, election_id)
                    return election_id, candidate_ids

                winner_election_id, winner_candidate_ids = create_result_election(
                    "Synthetic HOD winner", (2, 1)
                )
                tie_election_id, tie_candidate_ids = create_result_election(
                    "Synthetic HOD tie", (1, 1)
                )
                zero_election_id, zero_candidate_ids = create_result_election(
                    "Synthetic HOD zero votes", (0, 0)
                )
                elapsed_election_id, elapsed_candidate_ids = create_result_election(
                    "Synthetic elapsed HOD result", (1, 0), status="OPEN"
                )
                cur.execute(
                    "SELECT COUNT(*) FROM ballots WHERE election_id = %s;",
                    (winner_election_id,),
                )
                winner_ballots_before = cur.fetchone()[0]

        hod_client = self._hod_client(hod_account_id)
        headers = {"X-Requested-With": "XMLHttpRequest"}

        winner_response = hod_client.get(
            f"/api/hod/elections/{winner_election_id}/results", headers=headers
        )
        self.assertEqual(winner_response.status_code, 200, winner_response.get_json())
        winner_result = winner_response.get_json()["result"]
        self.assertEqual(winner_result["election"]["semester"], 1)
        self.assertEqual(winner_result["ballot_count"], 3)
        self.assertEqual(winner_result["participation_count"], 3)
        self.assertEqual(winner_result["eligible_voters"], 3)
        self.assertTrue(winner_result["integrity_check"])
        self.assertFalse(winner_result["is_tie"])
        self.assertEqual(
            {candidate["id"]: candidate["vote_count"] for candidate in winner_result["candidates"]},
            {winner_candidate_ids[0]: 2, winner_candidate_ids[1]: 1},
        )
        self.assertEqual(
            {candidate["id"]: candidate["vote_percentage"] for candidate in winner_result["candidates"]},
            {winner_candidate_ids[0]: 66.67, winner_candidate_ids[1]: 33.33},
        )
        self.assertEqual(
            [candidate["id"] for candidate in winner_result["winners"]],
            [winner_candidate_ids[0]],
        )

        tie_response = hod_client.get(
            f"/api/hod/elections/{tie_election_id}/results", headers=headers
        )
        self.assertEqual(tie_response.status_code, 200, tie_response.get_json())
        tie_result = tie_response.get_json()["result"]
        self.assertTrue(tie_result["is_tie"])
        self.assertEqual(
            {candidate["id"] for candidate in tie_result["winners"]},
            set(tie_candidate_ids),
        )
        self.assertNotEqual(
            {candidate["id"] for candidate in winner_result["candidates"]},
            {candidate["id"] for candidate in tie_result["candidates"]},
        )

        zero_response = hod_client.get(
            f"/api/hod/elections/{zero_election_id}/results", headers=headers
        )
        self.assertEqual(zero_response.status_code, 200, zero_response.get_json())
        zero_result = zero_response.get_json()["result"]
        self.assertEqual(zero_result["ballot_count"], 0)
        self.assertEqual(zero_result["winners"], [])
        self.assertFalse(zero_result["is_tie"])
        self.assertEqual(
            {candidate["id"]: candidate["vote_count"] for candidate in zero_result["candidates"]},
            {zero_candidate_ids[0]: 0, zero_candidate_ids[1]: 0},
        )

        # An election can expire while the HOD is away. The results endpoint
        # must close it and calculate the aggregate in its one transaction.
        elapsed_response = hod_client.get(
            f"/api/hod/elections/{elapsed_election_id}/results", headers=headers
        )
        self.assertEqual(elapsed_response.status_code, 200, elapsed_response.get_json())
        elapsed_result = elapsed_response.get_json()["result"]
        self.assertEqual(elapsed_result["election"]["status"], "CLOSED")
        self.assertEqual(elapsed_result["ballot_count"], 1)
        self.assertEqual(
            {candidate["id"]: candidate["vote_count"] for candidate in elapsed_result["candidates"]},
            {elapsed_candidate_ids[0]: 1, elapsed_candidate_ids[1]: 0},
        )
        self.assertEqual([candidate["id"] for candidate in elapsed_result["winners"]], [
            elapsed_candidate_ids[0]
        ])

        # Use a real HOD assigned to a different branch. A fabricated account
        # only exercises the session guard (403), not election scoping.
        outside_hod_account_id, _outside_branch_id = self._new_hod_election_fixture()
        unauthorized_client = self._hod_client(outside_hod_account_id)
        self.assertEqual(
            unauthorized_client.get(
                f"/api/hod/elections/{winner_election_id}/results", headers=headers
            ).status_code,
            404,
        )

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM ballots WHERE election_id = %s;",
                    (winner_election_id,),
                )
                self.assertEqual(cur.fetchone()[0], winner_ballots_before)

    @classmethod
    def _new_principal_selection_fixture(cls):
        """Create declared CR/FR winners plus excluded control records."""
        cls.fixture_number += 1
        number = cls.fixture_number
        with psycopg.connect(cls.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO branches (name, code) VALUES (%s, %s) RETURNING id;",
                    (f"Selection Branch {number}", f"S{number:03d}"),
                )
                branch_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO accounts (email, role, full_name)
                    VALUES (%s, 'PRINCIPAL', 'Selection Principal') RETURNING id;
                    """,
                    (f"selection-principal-{number}@example.test",),
                )
                principal_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO accounts (email, role, full_name)
                    VALUES (%s, 'HOD', 'Selection HOD') RETURNING id;
                    """,
                    (f"selection-hod-{number}@example.test",),
                )
                hod_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO hod_assignments (account_id, branch_id) VALUES (%s, %s);",
                    (hod_id, branch_id),
                )

                student_ids = {}
                account_ids = {}
                for label, usn_suffix in (
                    ("CR winner", "CW"),
                    ("FR winner", "FW"),
                    ("Losing candidate", "LC"),
                    ("Custom winner", "XW"),
                    ("Eligible voter", "EV"),
                    ("Ineligible voter", "IV"),
                ):
                    cur.execute(
                        """
                        INSERT INTO accounts (email, role, full_name)
                        VALUES (%s, 'STUDENT', %s) RETURNING id;
                        """,
                        (f"selection-{label.lower().replace(' ', '-')}-{number}@example.test", label),
                    )
                    account_id = cur.fetchone()[0]
                    account_ids[label] = account_id
                    cur.execute(
                        """
                        INSERT INTO students (
                            account_id, usn, full_name, branch_id, semester,
                            admission_year, academic_year
                        ) VALUES (%s, %s, %s, %s, 4, 2025, 2026)
                        RETURNING id;
                        """,
                        (account_id, f"4UB25{usn_suffix}{number:03d}", label, branch_id),
                    )
                    student_ids[label] = cur.fetchone()[0]

                def source_election(election_type, title):
                    cur.execute(
                        """
                        INSERT INTO elections (
                            title, election_type, branch_id, admission_year,
                            academic_year, semester, duration_minutes, opens_at,
                            closes_at, status, created_by
                        ) VALUES (
                            %s, %s, %s, 2025, 2026, 4, 30,
                            CURRENT_TIMESTAMP - INTERVAL '2 hours',
                            CURRENT_TIMESTAMP - INTERVAL '1 hour', 'CLOSED', %s
                        ) RETURNING id;
                        """,
                        (title, election_type, branch_id, hod_id),
                    )
                    return cur.fetchone()[0]

                cr_election_id = source_election("CR", f"Selection CR {number}")
                fr_election_id = source_election("FR", f"Selection FR {number}")
                custom_election_id = source_election("CUSTOM", f"Selection custom {number}")

                def approved_candidate(election_id, student_id, symbol_key):
                    cur.execute(
                        """
                        INSERT INTO candidates (
                            election_id, student_id, symbol_key, is_approved, review_status
                        ) VALUES (%s, %s, %s, TRUE, 'APPROVED') RETURNING id;
                        """,
                        (election_id, student_id, symbol_key),
                    )
                    return cur.fetchone()[0]

                cr_winner_id = approved_candidate(
                    cr_election_id, student_ids["CR winner"], "book"
                )
                losing_candidate_id = approved_candidate(
                    cr_election_id, student_ids["Losing candidate"], "gear"
                )
                fr_winner_id = approved_candidate(
                    fr_election_id, student_ids["FR winner"], "compass"
                )
                custom_winner_id = approved_candidate(
                    custom_election_id, student_ids["Custom winner"], "lamp"
                )
                cur.executemany(
                    """
                    INSERT INTO election_official_winners (
                        election_id, candidate_id, vote_count, vote_percentage, winner_status
                    ) VALUES (%s, %s, 10, 100, 'WINNER');
                    """,
                    [
                        (cr_election_id, cr_winner_id),
                        (fr_election_id, fr_winner_id),
                        (custom_election_id, custom_winner_id),
                    ],
                )

                cur.execute(
                    """
                    INSERT INTO elections (
                        title, election_type, duration_minutes, opens_at,
                        closes_at, status, created_by
                    ) VALUES (
                        %s, 'PRESIDENT', 30, CURRENT_TIMESTAMP,
                        CURRENT_TIMESTAMP + INTERVAL '30 minutes', 'DRAFT', %s
                    ) RETURNING id;
                    """,
                    (f"Selection college draft {number}", principal_id),
                )
                draft_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO election_eligible_branches (election_id, branch_id) VALUES (%s, %s);",
                    (draft_id, branch_id),
                )

        return {
            "principal_id": principal_id,
            "hod_id": hod_id,
            "draft_id": draft_id,
            "winner_source_ids": {cr_winner_id, fr_winner_id},
            "winner_student_ids": {
                student_ids["CR winner"], student_ids["FR winner"]
            },
            "winner_emails": {
                f"selection-cr-winner-{number}@example.test",
                f"selection-fr-winner-{number}@example.test",
            },
            "losing_candidate_id": losing_candidate_id,
            "custom_winner_id": custom_winner_id,
            "voter_account_id": account_ids["CR winner"],
            "ineligible_voter_account_id": account_ids["Eligible voter"],
            "ineligible_voter_student_id": student_ids["Eligible voter"],
        }

    @classmethod
    def _new_principal_conduct_fixture(cls):
        """Create two configured college positions from the same HOD winners."""
        fixture = cls._new_principal_selection_fixture()
        president_draft_id = fixture["draft_id"]

        with psycopg.connect(cls.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT branch_id FROM election_eligible_branches WHERE election_id = %s;",
                    (president_draft_id,),
                )
                branch_id = cur.fetchone()[0]
                cur.execute("""
                    INSERT INTO elections (
                        title, election_type, duration_minutes, opens_at,
                        closes_at, status, created_by
                    ) VALUES (
                        %s, 'JOINT_SECRETARY', 30, CURRENT_TIMESTAMP,
                        CURRENT_TIMESTAMP + INTERVAL '30 minutes', 'DRAFT', %s
                    ) RETURNING id;
                """, (f"Joint Secretary draft {cls.fixture_number}", fixture["principal_id"]))
                joint_draft_id = cur.fetchone()[0]
                cur.execute(
                    "INSERT INTO election_eligible_branches (election_id, branch_id) VALUES (%s, %s);",
                    (joint_draft_id, branch_id),
                )

        return {
            **fixture,
            "president_draft_id": president_draft_id,
            "joint_draft_id": joint_draft_id,
        }

    @classmethod
    def _new_activation_fixture(cls, expires_in_hours=24):
        cls.fixture_number += 1
        number = cls.fixture_number
        token = f"synthetic-activation-token-{number}"
        token_hash = hashlib.sha256(token.encode("utf-8")).digest()
        with psycopg.connect(cls.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO branches (name, code) VALUES (%s, %s) RETURNING id;",
                    (f"Token Branch {number}", f"K{number:03d}"),
                )
                branch_id = cur.fetchone()[0]
                email = f"activation-{number}@example.test"
                cur.execute(
                    """
                    INSERT INTO accounts (email, role, full_name)
                    VALUES (%s, 'STUDENT', 'Synthetic Activation Student')
                    RETURNING id;
                    """,
                    (email,),
                )
                account_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO students (
                        account_id, usn, full_name, branch_id, semester,
                        admission_year, academic_year
                    ) VALUES (%s, %s, 'Synthetic Activation Student', %s, 4, 2026, 2026)
                    RETURNING id;
                    """,
                    (account_id, f"4UB26AK{number:03d}", branch_id),
                )
                student_id = cur.fetchone()[0]
                cur.execute(
                    """
                    INSERT INTO student_activation_tokens (
                        account_id, token_hash, expires_at
                    ) VALUES (%s, %s, CURRENT_TIMESTAMP + (%s * INTERVAL '1 hour'));
                    """,
                    (account_id, token_hash, expires_in_hours),
                )
        return account_id, student_id, email, token

    def _counts(self, election_id):
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM voter_participation WHERE election_id = %s),
                        (SELECT COUNT(*) FROM ballots WHERE election_id = %s),
                        (SELECT COUNT(*) FROM audit_events
                         WHERE election_id = %s AND event_type = 'VOTE_RECORDED');
                    """,
                    (election_id, election_id, election_id),
                )
                return cur.fetchone()

    def test_principal_selection_persists_only_declared_cr_fr_winners(self):
        fixture = self._new_principal_selection_fixture()
        draft_id = fixture["draft_id"]
        client = self._principal_client(fixture["principal_id"])
        endpoint = f"/api/principal/elections/{draft_id}/representatives"

        available = client.get(endpoint)
        self.assertEqual(available.status_code, 200)
        representatives = available.get_json()["representatives"]
        visible_source_ids = {
            representative["source_candidate_id"]
            for representative in representatives
        }
        self.assertEqual(visible_source_ids, fixture["winner_source_ids"])
        self.assertNotIn(fixture["losing_candidate_id"], visible_source_ids)
        self.assertNotIn(fixture["custom_winner_id"], visible_source_ids)
        self.assertTrue(all(not representative["selected"] for representative in representatives))

        selected_source_ids = sorted(fixture["winner_source_ids"])
        saved = client.put(
            endpoint,
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={"source_candidate_ids": selected_source_ids},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(
            {
                representative["source_candidate_id"]
                for representative in saved.get_json()["representatives"]
                if representative["selected"]
            },
            fixture["winner_source_ids"],
        )

        # Simulate a draft saved by the previous branch-wide eligibility
        # workflow. Continuing must preserve its selections and repair only
        # the derived voter list.
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM voter_eligibility WHERE election_id = %s;",
                    (draft_id,),
                )
                cur.execute(
                    "INSERT INTO voter_eligibility (election_id, student_id) VALUES (%s, %s);",
                    (draft_id, fixture["ineligible_voter_student_id"]),
                )

        # A new GET is the page-refresh equivalent: it must restore the same
        # draft-scoped rows and persisted selected state.
        restored = client.get(endpoint)
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(
            {
                representative["source_candidate_id"]
                for representative in restored.get_json()["representatives"]
                if representative["selected"]
            },
            fixture["winner_source_ids"],
        )

        duplicate = client.put(
            endpoint,
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={"source_candidate_ids": [selected_source_ids[0], selected_source_ids[0]]},
        )
        self.assertEqual(duplicate.status_code, 400)

        continued = client.post(
            f"{endpoint}/continue",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(continued.status_code, 200)
        self.assertEqual(continued.get_json()["election_id"], draft_id)
        self.assertEqual(continued.get_json()["selected_representative_count"], 2)
        self.assertEqual(continued.get_json()["eligible_voter_count"], 2)

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT source_candidate_id
                    FROM college_election_representative_selections
                    WHERE election_id = %s
                    ORDER BY source_candidate_id;
                    """,
                    (draft_id,),
                )
                self.assertEqual(
                    {row[0] for row in cur.fetchall()},
                    fixture["winner_source_ids"],
                )
                cur.execute(
                    "SELECT student_id FROM voter_eligibility WHERE election_id = %s;",
                    (draft_id,),
                )
                self.assertEqual(
                    {row[0] for row in cur.fetchall()},
                    fixture["winner_student_ids"],
                )

    def test_principal_conduct_lifecycle_preserves_symbols_and_locks_the_ballot(self):
        fixture = self._new_principal_conduct_fixture()
        principal = self._principal_client(fixture["principal_id"])
        president_id = fixture["president_draft_id"]
        joint_id = fixture["joint_draft_id"]
        headers = {"X-Requested-With": "XMLHttpRequest"}

        def save_selection(election_id, source_ids):
            response = principal.put(
                f"/api/principal/elections/{election_id}/representatives",
                headers=headers,
                json={"source_candidate_ids": sorted(source_ids)},
            )
            self.assertEqual(response.status_code, 200)
            return {
                item["source_candidate_id"]: item["selection_id"]
                for item in response.get_json()["representatives"]
                if item["selected"]
            }

        president_selections = save_selection(
            president_id, fixture["winner_source_ids"]
        )
        joint_source_id = min(fixture["winner_source_ids"])
        joint_selections = save_selection(joint_id, {joint_source_id})

        # A selection stored under another draft cannot be used to bypass the
        # same-draft eligibility check.
        unselected = principal.post(
            f"/api/principal/elections/{president_id}/candidates",
            headers=headers,
            json={"selection_id": joint_selections[joint_source_id]},
        )
        self.assertEqual(unselected.status_code, 409)

        # Publishing without an approved, valid candidate is rejected.
        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{president_id}/publish", headers=headers
            ).status_code,
            409,
        )
        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{joint_id}/close", headers=headers
            ).status_code,
            409,
        )

        president_candidates = []
        for source_id in sorted(fixture["winner_source_ids"]):
            response = principal.post(
                f"/api/principal/elections/{president_id}/candidates",
                headers=headers,
                json={"selection_id": president_selections[source_id]},
            )
            self.assertEqual(response.status_code, 201)
            president_candidates.append(response.get_json()["candidate"])

        self.assertEqual(
            {candidate["symbol_key"] for candidate in president_candidates},
            {"book", "compass"},
        )
        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{president_id}/candidates",
                headers=headers,
                json={"selection_id": president_selections[min(fixture["winner_source_ids"])]},
            ).status_code,
            409,
        )
        assigned_president = principal.get(
            f"/api/principal/elections/{president_id}/candidates",
            headers=headers,
        )
        self.assertEqual(assigned_president.status_code, 200)
        self.assertEqual(
            {candidate["id"] for candidate in assigned_president.get_json()["candidates"]},
            {candidate["id"] for candidate in president_candidates},
        )
        self.assertEqual(
            {
                candidate["selection_id"]
                for candidate in assigned_president.get_json()["candidates"]
            },
            set(president_selections.values()),
        )
        for candidate in president_candidates:
            self.assertEqual(
                principal.post(
                    f"/api/principal/elections/{president_id}/candidates/{candidate['id']}/approve",
                    headers=headers,
                ).status_code,
                200,
            )

        # A configured Joint Secretary position can be published with its own
        # selected candidate, without changing the source symbol.
        joint_candidate_response = principal.post(
            f"/api/principal/elections/{joint_id}/candidates",
            headers=headers,
            json={"selection_id": joint_selections[joint_source_id]},
        )
        self.assertEqual(joint_candidate_response.status_code, 201)
        joint_candidate = joint_candidate_response.get_json()["candidate"]
        self.assertIn(joint_candidate["symbol_key"], {"book", "compass"})
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT symbol_key, preserved_symbol_key
                    FROM candidates
                    WHERE election_id = %s
                    ORDER BY id;
                    """,
                    (president_id,),
                )
                self.assertEqual(
                    set(cur.fetchall()),
                    {(None, "book"), (None, "compass")},
                )
                cur.execute(
                    """
                    SELECT symbol_key, preserved_symbol_key
                    FROM candidates
                    WHERE election_id = %s;
                    """,
                    (joint_id,),
                )
                self.assertEqual(
                    cur.fetchone(), (None, joint_candidate["symbol_key"])
                )
        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{joint_id}/candidates/{joint_candidate['id']}/approve",
                headers=headers,
            ).status_code,
            200,
        )
        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{joint_id}/publish", headers=headers
            ).status_code,
            200,
        )

        # Starting from DRAFT is forbidden even after candidate approval.
        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{president_id}/start", headers=headers
            ).status_code,
            409,
        )
        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{president_id}/publish", headers=headers
            ).status_code,
            200,
        )
        with patch("app.send_principal_election_open_email") as notify:
            self.assertEqual(
                principal.post(
                    f"/api/principal/elections/{president_id}/start", headers=headers
                ).status_code,
                200,
            )
        self.assertEqual(notify.call_count, 2)
        self.assertEqual(
            {call.args[0] for call in notify.call_args_list},
            fixture["winner_emails"],
        )

        student = self._student_client(fixture["voter_account_id"])
        available = student.get("/api/student/elections")
        self.assertEqual(available.status_code, 200)
        president_ballot = next(
            election
            for election in available.get_json()["elections"]
            if election["id"] == president_id
        )
        self.assertEqual(
            {candidate["id"] for candidate in president_ballot["candidates"]},
            {candidate["id"] for candidate in president_candidates},
        )
        self.assertEqual(
            {candidate["symbol_key"] for candidate in president_ballot["candidates"]},
            {"book", "compass"},
        )

        chosen_candidate_id = president_candidates[0]["id"]
        vote_request = {"headers": headers, "json": {"candidate_id": chosen_candidate_id}}
        self.assertEqual(
            student.post(
                f"/api/student/elections/{president_id}/vote", **vote_request
            ).status_code,
            201,
        )
        self.assertEqual(
            student.post(
                f"/api/student/elections/{president_id}/vote", **vote_request
            ).status_code,
            409,
        )
        ineligible_student = self._student_client(
            fixture["ineligible_voter_account_id"]
        )
        self.assertEqual(
            ineligible_student.post(
                f"/api/student/elections/{president_id}/vote", **vote_request
            ).status_code,
            403,
        )
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'ballots';
                """)
                ballot_columns = {row[0] for row in cur.fetchall()}
        self.assertNotIn("student_id", ballot_columns)
        self.assertNotIn("account_id", ballot_columns)

        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{president_id}/close", headers=headers
            ).status_code,
            200,
        )
        self.assertEqual(
            principal.post(
                f"/api/principal/elections/{president_id}/candidates",
                headers=headers,
                json={"selection_id": president_selections[min(fixture["winner_source_ids"])]},
            ).status_code,
            409,
        )
        self.assertEqual(
            student.post(
                f"/api/student/elections/{president_id}/vote", **vote_request
            ).status_code,
            409,
        )
        principal_result = principal.get(
            f"/api/principal/elections/{president_id}/results", headers=headers
        )
        self.assertEqual(principal_result.status_code, 200, principal_result.get_json())
        self.assertEqual(
            principal_result.get_json()["result"]["election"]["id"], president_id
        )
        self.assertEqual(
            student.get(
                f"/api/student/elections/{president_id}/results", headers=headers
            ).status_code,
            403,
        )
        self.assertEqual(
            self._hod_client(fixture["hod_id"]).get(
                f"/api/hod/elections/{president_id}/results", headers=headers
            ).status_code,
            404,
        )

    @staticmethod
    def _smtp_environment():
        return patch.dict(os.environ, {
            "EMAIL_TEST_MODE": "false",
            "SMTP_EMAIL": "sender@example.test",
            "SMTP_APP_PASSWORD": "synthetic-test-password",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": "587",
            "SMTP_USERNAME": "sender@example.test",
            "SMTP_FROM_EMAIL": "sender@example.test",
            "SMTP_USE_SSL": "false",
            "SMTP_USE_STARTTLS": "true",
            "STUDENT_ACTIVATION_URL": "https://portal.example.test/student-activate",
        }, clear=False)

    def _cancel_pending_activation_jobs(self):
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE student_activation_email_jobs
                    SET status = 'CANCELLED', locked_at = NULL,
                        next_attempt_at = NULL
                    WHERE status IN ('PENDING', 'PROCESSING');
                """)

    def test_valid_vote_then_ambiguous_retry_records_one_participation_and_ballot(self):
        account_id, election_id, candidate_id = self._new_vote_fixture()
        client = self._student_client(account_id)
        request = {
            "headers": {"X-Requested-With": "XMLHttpRequest"},
            "json": {"candidate_id": candidate_id},
        }
        self.assertEqual(
            client.post(f"/api/student/elections/{election_id}/vote", **request).status_code,
            201,
        )
        # A client that timed out after the commit may retry safely: it cannot
        # create a second participation row or anonymous ballot.
        self.assertEqual(
            client.post(f"/api/student/elections/{election_id}/vote", **request).status_code,
            409,
        )
        self.assertEqual(self._counts(election_id), (1, 1, 1))

    def test_simultaneous_votes_for_one_student_allow_exactly_one(self):
        account_id, election_id, candidate_id = self._new_vote_fixture()

        def submit():
            client = self._student_client(account_id)
            return client.post(
                f"/api/student/elections/{election_id}/vote",
                headers={"X-Requested-With": "XMLHttpRequest"},
                json={"candidate_id": candidate_id},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(lambda _: submit(), range(2)))
        self.assertEqual(sorted(statuses), [201, 409])
        self.assertEqual(self._counts(election_id), (1, 1, 1))

    def test_ballot_insert_failure_rolls_back_participation(self):
        account_id, election_id, candidate_id = self._new_vote_fixture()
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE FUNCTION reject_synthetic_ballot() RETURNS trigger AS $$
                    BEGIN
                        RAISE EXCEPTION 'synthetic ballot failure';
                    END;
                    $$ LANGUAGE plpgsql;
                """)
                cur.execute(f"""
                    CREATE TRIGGER reject_synthetic_ballot_trigger
                    BEFORE INSERT ON ballots
                    FOR EACH ROW WHEN (NEW.election_id = {election_id})
                    EXECUTE FUNCTION reject_synthetic_ballot();
                """)

        response = self._student_client(account_id).post(
            f"/api/student/elections/{election_id}/vote",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={"candidate_id": candidate_id},
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self._counts(election_id), (0, 0, 0))

    def test_individual_registration_creates_one_pending_activation_job(self):
        hod_account_id, _branch_id, number = self._new_hod_fixture()
        email = f"new-student-{number}@example.test"
        response = self._hod_client(hod_account_id).post(
            "/api/hod/students",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "name": "Synthetic New Student",
                "usn": f"4UB26AR{number:03d}",
                "email": email,
                "semester": 4,
                "admission_year": 2026,
                "academic_year": 2026,
            },
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.get_json()["activation_email_queued"])

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT a.email, COUNT(j.id), MIN(j.status)
                    FROM accounts a
                    JOIN student_activation_email_jobs j ON j.account_id = a.id
                    WHERE LOWER(a.email) = %s
                    GROUP BY a.email;
                    """,
                    (email,),
                )
                row = cur.fetchone()
        self.assertEqual(row, (email, 1, "PENDING"))

    @patch("app.smtplib.SMTP")
    def test_worker_sends_to_registered_email_then_records_sent(self, smtp):
        # Other tests intentionally leave their registration job pending. This
        # worker test must claim only the job whose recipient it asserts.
        self._cancel_pending_activation_jobs()

        account_id, _student_id, email, _token = self._new_activation_fixture()
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO student_activation_email_jobs (account_id) VALUES (%s);",
                    (account_id,),
                )

        with self._smtp_environment():
            summary = process_pending_activation_emails(limit=1)

        self.assertEqual(summary, {"attempted": 1, "sent": 1, "failed": 0, "skipped": 0})
        server = smtp.return_value.__enter__.return_value
        message = server.send_message.call_args.args[0]
        self.assertEqual(message["To"], email)

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT status, attempts, sent_at IS NOT NULL,
                           (
                               SELECT COUNT(*)
                               FROM student_activation_tokens t
                               WHERE t.account_id = %s AND t.used_at IS NULL
                           )
                    FROM student_activation_email_jobs
                    WHERE account_id = %s;
                    """,
                    (account_id, account_id),
                )
                self.assertEqual(cur.fetchone(), ("SENT", 1, True, 1))

    def test_bulk_import_queues_one_pending_job_for_each_registered_student(self):
        hod_account_id, _branch_id, number = self._new_hod_fixture()
        students = [
            {
                "name": "Synthetic Bulk One",
                "usn": f"4UB26BU{number:03d}",
                "email": f"bulk-one-{number}@example.test",
            },
            {
                "name": "Synthetic Bulk Two",
                "usn": f"4UB26BV{number:03d}",
                "email": f"bulk-two-{number}@example.test",
            },
        ]
        response = self._hod_client(hod_account_id).post(
            "/api/hod/students/bulk-upload/import",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "students": students,
                "admission_year": 2026,
                "academic_year": 2026,
                "semester": 4,
            },
        )

        self.assertEqual(response.status_code, 201)
        payload = response.get_json()
        self.assertEqual(payload["registered_students"], 2)
        self.assertEqual(payload["rejected_count"], 0)
        self.assertEqual(payload["activation_emails_queued"], 2)
        self.assertEqual(payload["activation_emails_pending"], 2)
        self.assertEqual(payload["activation_emails_sent"], 0)
        self.assertEqual(payload["activation_emails_failed"], 0)

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT a.email, s.usn, j.status
                    FROM student_activation_email_jobs j
                    JOIN accounts a ON a.id = j.account_id
                    JOIN students s ON s.account_id = a.id
                    WHERE a.email = ANY(%s)
                    ORDER BY a.email;
                """, ([student["email"] for student in students],))
                rows = cur.fetchall()

        self.assertEqual(rows, [
            (students[0]["email"], students[0]["usn"], "PENDING"),
            (students[1]["email"], students[1]["usn"], "PENDING"),
        ])

    def test_bulk_import_rejects_conflicts_without_queuing_an_extra_job(self):
        hod_account_id, _branch_id, number = self._new_hod_fixture()
        duplicate_email = f"bulk-duplicate-{number}@example.test"
        individual = self._hod_client(hod_account_id).post(
            "/api/hod/students",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "name": "Existing Student",
                "usn": f"4UB26BW{number:03d}",
                "email": duplicate_email,
                "semester": 4,
                "admission_year": 2026,
                "academic_year": 2026,
            },
        )
        self.assertEqual(individual.status_code, 201)

        accepted_email = f"bulk-accepted-{number}@example.test"
        response = self._hod_client(hod_account_id).post(
            "/api/hod/students/bulk-upload/import",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "students": [
                    {
                        "name": "Duplicate Email",
                        "usn": f"4UB26BX{number:03d}",
                        "email": duplicate_email,
                    },
                    {
                        "name": "Accepted Student",
                        "usn": f"4UB26BY{number:03d}",
                        "email": accepted_email,
                    },
                ],
                "admission_year": 2026,
                "academic_year": 2026,
                "semester": 4,
            },
        )

        self.assertEqual(response.status_code, 201)
        payload = response.get_json()
        self.assertEqual(payload["registered_students"], 1)
        self.assertEqual(payload["rejected_count"], 1)
        self.assertEqual(payload["activation_emails_queued"], 1)

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT a.email, COUNT(j.id)
                    FROM accounts a
                    LEFT JOIN student_activation_email_jobs j ON j.account_id = a.id
                    WHERE a.email = ANY(%s)
                    GROUP BY a.email
                    ORDER BY a.email;
                """, ([duplicate_email, accepted_email],))
                rows = cur.fetchall()

        self.assertEqual(rows, [
            (accepted_email, 1),
            (duplicate_email, 1),
        ])

    def test_bulk_import_rejects_invalid_rows_before_any_activation_job_is_created(self):
        hod_account_id, _branch_id, number = self._new_hod_fixture()
        invalid_email = f"invalid-bulk-{number}"
        response = self._hod_client(hod_account_id).post(
            "/api/hod/students/bulk-upload/import",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "students": [{
                    "name": "Invalid Email Student",
                    "usn": f"4UB26BZ{number:03d}",
                    "email": invalid_email,
                }],
                "admission_year": 2026,
                "academic_year": 2026,
                "semester": 4,
            },
        )

        self.assertEqual(response.status_code, 400)
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT COUNT(*)
                    FROM student_activation_email_jobs j
                    JOIN accounts a ON a.id = j.account_id
                    WHERE a.email = %s;
                """, (invalid_email,))
                self.assertEqual(cur.fetchone(), (0,))

    @patch("app.smtplib.SMTP")
    def test_permanent_smtp_refusal_never_marks_an_activation_job_sent(self, smtp):
        self._cancel_pending_activation_jobs()
        account_id, _student_id, email, _token = self._new_activation_fixture()
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO student_activation_email_jobs (account_id) VALUES (%s);",
                    (account_id,),
                )

        smtp.return_value.__enter__.return_value.send_message.side_effect = (
            smtplib.SMTPRecipientsRefused({email: (550, b"synthetic rejection")})
        )
        with self._smtp_environment():
            summary = process_pending_activation_emails(limit=1)

        self.assertEqual(summary, {"attempted": 1, "sent": 0, "failed": 1, "skipped": 0})
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT status, attempts, sent_at IS NULL, failure_kind
                    FROM student_activation_email_jobs
                    WHERE account_id = %s;
                """, (account_id,))
                self.assertEqual(cur.fetchone(), ("FAILED", 1, True, "PERMANENT"))

    @patch("app.smtplib.SMTP")
    def test_temporary_smtp_failure_retries_then_records_sent(self, smtp):
        self._cancel_pending_activation_jobs()
        account_id, _student_id, _email, _token = self._new_activation_fixture()
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO student_activation_email_jobs (account_id) VALUES (%s);",
                    (account_id,),
                )

        smtp.return_value.__enter__.return_value.send_message.side_effect = TimeoutError(
            "synthetic timeout"
        )
        with self._smtp_environment():
            first_summary = process_pending_activation_emails(limit=1)
        self.assertEqual(first_summary, {"attempted": 1, "sent": 0, "failed": 1, "skipped": 0})

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT status, attempts, failure_kind, next_attempt_at > CURRENT_TIMESTAMP
                    FROM student_activation_email_jobs
                    WHERE account_id = %s;
                """, (account_id,))
                self.assertEqual(cur.fetchone(), ("PENDING", 1, "TEMPORARY", True))
                cur.execute("""
                    UPDATE student_activation_email_jobs
                    SET next_attempt_at = CURRENT_TIMESTAMP - INTERVAL '1 second'
                    WHERE account_id = %s;
                """, (account_id,))

        smtp.return_value.__enter__.return_value.send_message.side_effect = None
        smtp.return_value.__enter__.return_value.send_message.return_value = {}
        with self._smtp_environment():
            second_summary = process_pending_activation_emails(limit=1)
        self.assertEqual(second_summary, {"attempted": 1, "sent": 1, "failed": 0, "skipped": 0})

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT status, attempts, sent_at IS NOT NULL, failure_kind
                    FROM student_activation_email_jobs
                    WHERE account_id = %s;
                """, (account_id,))
                self.assertEqual(cur.fetchone(), ("SENT", 2, True, None))

    @patch("app.smtplib.SMTP")
    def test_one_bulk_invitation_failure_does_not_block_later_jobs(self, smtp):
        self._cancel_pending_activation_jobs()
        first_account_id, _first_student_id, first_email, _token = self._new_activation_fixture()
        second_account_id, _second_student_id, second_email, _token = self._new_activation_fixture()
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO student_activation_email_jobs (account_id) VALUES (%s), (%s);",
                    (first_account_id, second_account_id),
                )

        smtp.return_value.__enter__.return_value.send_message.side_effect = [
            smtplib.SMTPRecipientsRefused({first_email: (550, b"synthetic rejection")}),
            {},
        ]
        with self._smtp_environment():
            summary = process_pending_activation_emails(limit=2)

        self.assertEqual(summary, {"attempted": 2, "sent": 1, "failed": 1, "skipped": 0})
        server = smtp.return_value.__enter__.return_value
        self.assertEqual(server.send_message.call_count, 2)
        self.assertEqual(
            [call.args[0]["To"] for call in server.send_message.call_args_list],
            [first_email, second_email],
        )
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT a.email, j.status
                    FROM student_activation_email_jobs j
                    JOIN accounts a ON a.id = j.account_id
                    WHERE j.account_id = ANY(%s)
                    ORDER BY j.id;
                """, ([first_account_id, second_account_id],))
                self.assertEqual(cur.fetchall(), [
                    (first_email, "FAILED"),
                    (second_email, "SENT"),
                ])

    @patch("app.smtplib.SMTP")
    def test_worker_honors_batch_limit_for_pending_activation_jobs(self, smtp):
        self._cancel_pending_activation_jobs()
        account_ids = []
        for _ in range(3):
            account_id, _student_id, _email, _token = self._new_activation_fixture()
            account_ids.append(account_id)
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO student_activation_email_jobs (account_id) VALUES (%s);",
                    [(account_id,) for account_id in account_ids],
                )

        with self._smtp_environment():
            summary = process_pending_activation_emails(limit=2)

        self.assertEqual(summary, {"attempted": 2, "sent": 2, "failed": 0, "skipped": 0})
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT status, COUNT(*)
                    FROM student_activation_email_jobs
                    WHERE account_id = ANY(%s)
                    GROUP BY status
                    ORDER BY status;
                """, (account_ids,))
                self.assertEqual(cur.fetchall(), [("PENDING", 1), ("SENT", 2)])

    def test_pending_resend_reuses_the_single_outbox_job(self):
        hod_account_id, _branch_id, number = self._new_hod_fixture()
        email = f"resend-{number}@example.test"
        registered = self._hod_client(hod_account_id).post(
            "/api/hod/students",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "name": "Pending Resend Student",
                "usn": f"4UB26CA{number:03d}",
                "email": email,
                "semester": 4,
                "admission_year": 2026,
                "academic_year": 2026,
            },
        )
        self.assertEqual(registered.status_code, 201)
        student_id = registered.get_json()["student"]["id"]

        client = self._hod_client(hod_account_id)
        first = client.post(
            f"/api/hod/students/{student_id}/resend-activation",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        second = client.post(
            f"/api/hod/students/{student_id}/resend-activation",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.get_json()["activation_email_status"], "PENDING")

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT a.email, COUNT(j.id), MIN(j.status), MIN(j.attempts)
                    FROM accounts a
                    JOIN student_activation_email_jobs j ON j.account_id = a.id
                    WHERE a.email = %s
                    GROUP BY a.email;
                """, (email,))
                self.assertEqual(cur.fetchone(), (email, 1, "PENDING", 0))

    @patch("app.smtplib.SMTP")
    def test_resend_worker_delivers_to_the_registered_student_email(self, smtp):
        self._cancel_pending_activation_jobs()
        hod_account_id, _branch_id, number = self._new_hod_fixture()
        email = f"resend-delivery-{number}@example.test"
        registered = self._hod_client(hod_account_id).post(
            "/api/hod/students",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "name": "Resend Delivery Student",
                "usn": f"4UB26CB{number:03d}",
                "email": email,
                "semester": 4,
                "admission_year": 2026,
                "academic_year": 2026,
            },
        )
        self.assertEqual(registered.status_code, 201)
        student_id = registered.get_json()["student"]["id"]
        resent = self._hod_client(hod_account_id).post(
            f"/api/hod/students/{student_id}/resend-activation",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(resent.status_code, 200)

        with self._smtp_environment():
            summary = process_pending_activation_emails(limit=1)
        self.assertEqual(summary, {"attempted": 1, "sent": 1, "failed": 0, "skipped": 0})
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["To"], email)

    def test_activated_student_cannot_receive_another_activation_invitation(self):
        hod_account_id, _branch_id, number = self._new_hod_fixture()
        registered = self._hod_client(hod_account_id).post(
            "/api/hod/students",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "name": "Activated Student",
                "usn": f"4UB26CC{number:03d}",
                "email": f"activated-{number}@example.test",
                "semester": 4,
                "admission_year": 2026,
                "academic_year": 2026,
            },
        )
        self.assertEqual(registered.status_code, 201)
        student_id = registered.get_json()["student"]["id"]
        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT account_id FROM students WHERE id = %s;",
                    (student_id,),
                )
                account_id = cur.fetchone()[0]
                cur.execute("""
                    INSERT INTO account_credentials (account_id, password_hash)
                    VALUES (%s, 'synthetic-password-hash');
                """, (account_id,))

        response = self._hod_client(hod_account_id).post(
            f"/api/hod/students/{student_id}/resend-activation",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 404)

    def test_activation_creates_credentials_and_consumes_token(self):
        account_id, _student_id, _email, token = self._new_activation_fixture()
        request = {
            "headers": {"X-Requested-With": "XMLHttpRequest"},
            "json": {
                "token": token,
                "password": "synthetic-password-123",
                "confirm_password": "synthetic-password-123",
            },
        }
        client = app.test_client()
        self.assertEqual(
            client.post("/api/student/activation/complete", **request).status_code,
            200,
        )
        self.assertEqual(
            client.post("/api/student/activation/complete", **request).status_code,
            400,
        )

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM account_credentials WHERE account_id = %s;",
                    (account_id,),
                )
                self.assertIsNotNone(cur.fetchone())
                cur.execute(
                    """
                    SELECT used_at IS NOT NULL
                    FROM student_activation_tokens
                    WHERE account_id = %s;
                    """,
                    (account_id,),
                )
                self.assertEqual(cur.fetchone(), (True,))

    def test_activation_rejects_expired_token(self):
        account_id, _student_id, _email, token = self._new_activation_fixture(-1)
        response = app.test_client().post(
            "/api/student/activation/complete",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={
                "token": token,
                "password": "synthetic-password-123",
                "confirm_password": "synthetic-password-123",
            },
        )
        self.assertEqual(response.status_code, 400)

        with psycopg.connect(self.conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM account_credentials WHERE account_id = %s;",
                    (account_id,),
                )
                self.assertIsNone(cur.fetchone())


if __name__ == "__main__":
    unittest.main()
