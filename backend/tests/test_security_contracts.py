"""Database-safe regression tests for request guards and ballot separation.

These tests intentionally exercise only routes that are rejected before a
database lookup. They are safe to run against a configured production-like
database because they do not create, update, or query application records.
"""

from pathlib import Path
import sys
import unittest
from datetime import datetime, timezone
from email.message import EmailMessage
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch
import os
import smtplib
import inspect

# Make discovery from either the repository root or backend directory work.
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import (
    app,
    CANDIDATE_SYMBOLS,
    COLLEGE_ELECTION_POLICIES,
    compute_audit_event_hash,
    compute_election_result_commitment,
    is_retryable_email_failure,
    send_email_verification_otp,
    send_hod_setup_email,
    send_reset_email,
    send_student_activation_email,
    deliver_email,
    student_activation_link,
    valid_admission_year,
    valid_custom_election_year,
    valid_email_address,
    create_principal_election,
    list_principal_election_candidates,
    start_principal_election,
    publish_principal_election,
    create_hod_election,
    cast_student_vote,
    import_hod_students_bulk,
    _principal_eligible_candidates,
    _principal_ballot_readiness,
    continue_principal_representative_selection,
)


class AuthorizationAndBallotContractTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.client = app.test_client()

    def _set_session_role(self, role):
        with self.client.session_transaction() as session_data:
            session_data["account_id"] = 999999999
            session_data["role"] = role

    def test_state_changing_api_requires_request_verification_header(self):
        response = self.client.post("/api/auth/logout")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["status"], "error")

    def test_logout_with_request_verification_header_is_safe_when_anonymous(self):
        response = self.client.post(
            "/api/auth/logout",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ok")

    def test_session_restore_exposes_only_the_authenticated_user_profile(self):
        self.assertEqual(self.client.get("/api/auth/session").status_code, 401)
        with self.client.session_transaction() as session_data:
            session_data["account_id"] = 7
            session_data["email"] = "principal@example.test"
            session_data["role"] = "PRINCIPAL"
            session_data["full_name"] = "Synthetic Principal"
        response = self.client.get("/api/auth/session")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["user"], {
            "email": "principal@example.test",
            "role": "PRINCIPAL",
            "full_name": "Synthetic Principal",
        })

    def test_student_session_cannot_reach_principal_or_hod_routes(self):
        self._set_session_role("STUDENT")
        principal = self.client.get("/api/principal/dashboard")
        hod = self.client.get("/api/hod/elections")
        self.assertEqual(principal.status_code, 403)
        self.assertEqual(hod.status_code, 403)

    def test_hod_session_cannot_reach_principal_or_student_routes(self):
        self._set_session_role("HOD")
        principal = self.client.get("/api/principal/elections")
        student = self.client.get("/api/student/dashboard")
        self.assertEqual(principal.status_code, 403)
        self.assertEqual(student.status_code, 403)

    @patch.object(app.logger, "exception")
    @patch("app.get_db_connection", side_effect=RuntimeError("database unavailable"))
    def test_hod_database_outage_returns_a_json_service_error(self, _connection, logger):
        self._set_session_role("HOD")
        response = self.client.get("/api/hod/elections")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["status"], "error")
        logger.assert_called_once()

    def test_principal_session_cannot_reach_hod_or_student_routes(self):
        self._set_session_role("PRINCIPAL")
        hod = self.client.get("/api/hod/students")
        student = self.client.get("/api/student/voting-history")
        self.assertEqual(hod.status_code, 403)
        self.assertEqual(student.status_code, 403)

    def test_activation_endpoint_rejects_malformed_token_without_database_use(self):
        response = self.client.post(
            "/api/student/activation/complete",
            headers={"X-Requested-With": "XMLHttpRequest"},
            json={"token": "", "password": "password", "confirm_password": "password"},
        )
        self.assertEqual(response.status_code, 400)

    def test_schema_keeps_ballots_separate_from_voter_identity(self):
        schema = (Path(__file__).resolve().parents[1] / "schema.sql").read_text(
            encoding="utf-8"
        )
        ballot_section = schema.split("CREATE TABLE ballots", 1)[1].split(
            "CREATE TABLE voter_participation", 1
        )[0]
        participation_section = schema.split("CREATE TABLE voter_participation", 1)[1].split(
            "CREATE TABLE audit_events", 1
        )[0]
        self.assertNotIn("student_id", ballot_section.lower())
        self.assertIn("PRIMARY KEY (election_id, student_id)", participation_section)

    def test_candidate_symbols_are_server_owned_and_schema_backed(self):
        response = self.client.get("/api/candidate-symbols")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["symbols"], list(CANDIDATE_SYMBOLS))
        schema = (Path(__file__).resolve().parents[1] / "schema.sql").read_text(
            encoding="utf-8"
        )
        self.assertIn("symbol_key VARCHAR(32)", schema)
        self.assertIn("uq_candidates_election_symbol_key", schema)

    def test_audit_hash_is_deterministic_domain_separated_and_tamper_evident(self):
        previous = bytes(32)
        timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        payload = {"event": "candidate-approved", "candidate_id": 7}
        version_two = compute_audit_event_hash(
            previous, "CANDIDATE_APPROVED", payload, timestamp, 2
        )
        self.assertEqual(
            version_two,
            compute_audit_event_hash(
                previous, "CANDIDATE_APPROVED", dict(reversed(list(payload.items()))), timestamp, 2
            ),
        )
        self.assertNotEqual(
            version_two,
            compute_audit_event_hash(previous, "CANDIDATE_APPROVED", payload, timestamp, 1),
        )
        self.assertNotEqual(
            version_two,
            compute_audit_event_hash(
                previous, "CANDIDATE_APPROVED", {**payload, "candidate_id": 8}, timestamp, 2
            ),
        )

    def test_result_commitment_is_deterministic_and_contains_only_aggregate_input(self):
        aggregate = {
            "version": 1,
            "election_id": 4,
            "candidate_totals": [
                {"candidate_id": 2, "vote_count": 14},
                {"candidate_id": 9, "vote_count": 11},
            ],
            "eligible_voters": 40,
            "participation_count": 25,
            "ballot_count": 25,
        }
        commitment = compute_election_result_commitment(aggregate)
        self.assertEqual(commitment, compute_election_result_commitment(dict(aggregate)))
        self.assertNotEqual(
            commitment,
            compute_election_result_commitment({**aggregate, "ballot_count": 24}),
        )
        self.assertEqual(len(commitment), 64)

    def test_email_address_validation_rejects_header_injection(self):
        self.assertTrue(valid_email_address("student@example.edu"))
        self.assertFalse(valid_email_address("student@example"))
        self.assertFalse(valid_email_address("student@example.edu\r\nBcc: victim@example.edu"))

    def test_academic_year_inputs_are_limited_to_2022_through_2048(self):
        self.assertFalse(valid_admission_year(2021))
        self.assertTrue(valid_admission_year(2022))
        self.assertTrue(valid_admission_year(2048))
        self.assertFalse(valid_admission_year(2049))

        root = Path(__file__).resolve().parents[2]
        hod_source = (root / "frontend" / "src" / "HODDashboard.jsx").read_text(
            encoding="utf-8"
        )
        principal_source = (root / "frontend" / "src" / "App.jsx").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "Array.from({ length: 27 }, (_, index) => 2022 + index)",
            hod_source,
        )
        self.assertIn(
            "Array.from({ length: 27 }, (_, index) => 2022 + index)",
            principal_source,
        )

    def test_branded_email_templates_render_plain_and_html_without_sending(self):
        with patch("app.deliver_email") as deliver:
            send_student_activation_email(
                "student@example.edu", "Synthetic Student", "4UB23CS026", "test-token"
            )
            send_email_verification_otp("student@example.edu", "123456")
            send_hod_setup_email(
                "hod@example.edu", "test-token", "Synthetic HOD", "Computer Science"
            )
            send_reset_email("principal@example.edu", "test-token", "PRINCIPAL")

        self.assertEqual(deliver.call_count, 4)
        for call in deliver.call_args_list:
            message = call.args[0]
            self.assertIn("UBDTCE", message["Subject"] + message["From"])
            self.assertIsNotNone(message.get_body(preferencelist=("plain",)))
            self.assertIsNotNone(message.get_body(preferencelist=("html",)))

    def test_student_activation_link_uses_frontend_route_and_replaces_token(self):
        with patch.dict(os.environ, {}, clear=True):
            default_link = student_activation_link("synthetic-default-token")

        default_parsed = urlsplit(default_link)
        self.assertEqual(default_parsed.path, "/student-activate")
        self.assertEqual(
            parse_qs(default_parsed.query), {"token": ["synthetic-default-token"]}
        )

        with patch.dict(os.environ, {
            "STUDENT_ACTIVATION_URL": (
                "https://portal.example.test/student-activate?campaign=welcome&token=old"
            ),
        }, clear=False):
            link = student_activation_link("synthetic-token")

        parsed = urlsplit(link)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "portal.example.test")
        self.assertEqual(parsed.path, "/student-activate")
        self.assertEqual(
            parse_qs(parsed.query),
            {"campaign": ["welcome"], "token": ["synthetic-token"]},
        )

    @patch("app.smtplib.SMTP")
    def test_smtp_delivery_uses_starttls_and_accepts_one_recipient(self, smtp):
        message = EmailMessage()
        message["From"] = "UBDTCE Secure <sender@example.test>"
        message["To"] = "student@example.test"
        message["Subject"] = "Synthetic activation invitation"
        message.set_content("Synthetic test message")

        with patch.dict(os.environ, {
            "EMAIL_TEST_MODE": "false",
            "SMTP_EMAIL": "sender@example.test",
            "SMTP_APP_PASSWORD": "synthetic-test-password",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": "587",
            "SMTP_USERNAME": "sender@example.test",
            "SMTP_FROM_EMAIL": "sender@example.test",
            "SMTP_USE_SSL": "false",
            "SMTP_USE_STARTTLS": "true",
        }, clear=False):
            deliver_email(message)

        server = smtp.return_value.__enter__.return_value
        server.starttls.assert_called_once()
        server.login.assert_called_once_with(
            "sender@example.test", "synthetic-test-password"
        )
        server.send_message.assert_called_once_with(message)

    @patch("app.smtplib.SMTP")
    def test_smtp_delivery_rejects_insecure_transport(self, smtp):
        message = EmailMessage()
        message["To"] = "student@example.test"
        message.set_content("Synthetic test message")

        with patch.dict(os.environ, {
            "EMAIL_TEST_MODE": "false",
            "SMTP_EMAIL": "sender@example.test",
            "SMTP_APP_PASSWORD": "synthetic-test-password",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": "587",
            "SMTP_USERNAME": "sender@example.test",
            "SMTP_FROM_EMAIL": "sender@example.test",
            "SMTP_USE_SSL": "false",
            "SMTP_USE_STARTTLS": "false",
        }, clear=False):
            with self.assertRaisesRegex(RuntimeError, "Email service is not configured"):
                deliver_email(message)

        smtp.assert_not_called()

    @patch("app.smtplib.SMTP")
    def test_email_test_mode_is_not_reported_as_smtp_acceptance(self, smtp):
        message = EmailMessage()
        message["To"] = "student@example.test"
        message.set_content("Synthetic test message")

        with patch.dict(os.environ, {"EMAIL_TEST_MODE": "true"}, clear=False):
            self.assertFalse(deliver_email(message))

        smtp.assert_not_called()

    @patch("app.smtplib.SMTP")
    def test_smtp_recipient_refusal_is_not_treated_as_delivery(self, smtp):
        message = EmailMessage()
        message["From"] = "UBDTCE Secure <sender@example.test>"
        message["To"] = "student@example.test"
        message["Subject"] = "Synthetic activation invitation"
        message.set_content("Synthetic test message")
        smtp.return_value.__enter__.return_value.send_message.return_value = {
            "student@example.test": (550, b"recipient rejected"),
        }

        with patch.dict(os.environ, {
            "EMAIL_TEST_MODE": "false",
            "SMTP_EMAIL": "sender@example.test",
            "SMTP_APP_PASSWORD": "synthetic-test-password",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": "587",
            "SMTP_USERNAME": "sender@example.test",
            "SMTP_FROM_EMAIL": "sender@example.test",
            "SMTP_USE_SSL": "false",
            "SMTP_USE_STARTTLS": "true",
        }, clear=False):
            with self.assertRaises(smtplib.SMTPRecipientsRefused):
                deliver_email(message)

    def test_frontend_student_activation_extracts_token_and_calls_activation_api(self):
        source = (
            Path(__file__).resolve().parents[2]
            / "frontend"
            / "src"
            / "App.jsx"
        ).read_text(encoding="utf-8")
        self.assertIn('currentAuthPath === "/student-activate"', source)
        self.assertIn('const token = params.get("token") || recoveryToken;', source)
        self.assertIn('`${API_BASE}/student/activation/complete`', source)

    def test_smtp_retry_classification_handles_temporary_and_permanent_failures(self):
        self.assertTrue(is_retryable_email_failure(smtplib.SMTPResponseException(421, b"busy")))
        self.assertFalse(is_retryable_email_failure(smtplib.SMTPResponseException(550, b"rejected")))
        self.assertTrue(is_retryable_email_failure(TimeoutError("test timeout")))

    def test_presidential_voter_snapshot_is_derived_from_saved_representatives(self):
        source = inspect.getsource(create_principal_election)
        self.assertNotIn("INSERT INTO voter_eligibility", source)
        self.assertIn("voter snapshot is populated exclusively", source)

        from app import _sync_principal_representative_voter_eligibility

        sync_source = inspect.getsource(
            _sync_principal_representative_voter_eligibility
        )
        self.assertIn("college_election_representative_selections", sync_source)
        self.assertIn("DELETE FROM voter_eligibility", sync_source)
        self.assertIn("INSERT INTO voter_eligibility", sync_source)

    def test_college_candidate_policy_is_enforced_server_side(self):
        self.assertEqual(
            COLLEGE_ELECTION_POLICIES["PRESIDENT"]["winner_types"], ("CR", "FR")
        )
        self.assertEqual(
            COLLEGE_ELECTION_POLICIES["JOINT_SECRETARY"]["winner_types"], ("CR", "FR")
        )
        self.assertEqual(
            COLLEGE_ELECTION_POLICIES["CULTURAL"]["winner_types"], ("CR", "FR")
        )
        self.assertNotIn(
            "CUSTOM", COLLEGE_ELECTION_POLICIES["PRESIDENT"]["winner_types"]
        )
        self.assertNotIn(
            "CUSTOM", COLLEGE_ELECTION_POLICIES["JOINT_SECRETARY"]["winner_types"]
        )
        source = inspect.getsource(_principal_eligible_candidates)
        self.assertIn("source_election.election_type = ANY(%s::text[])", source)
        self.assertIn("source_election.status = 'CLOSED'", source)
        self.assertIn("election_official_winners", source)
        self.assertIn("source.symbol_key", source)
        readiness_source = inspect.getsource(_principal_ballot_readiness)
        self.assertIn("_principal_eligible_candidates", readiness_source)
        self.assertIn("preserved_symbol_key", readiness_source)
        self.assertIn("voter_eligibility_matches_selection", readiness_source)
        start_source = inspect.getsource(start_principal_election)
        self.assertIn('election[4] != "SCHEDULED"', start_source)
        self.assertIn("_principal_ballot_readiness", start_source)
        publish_source = inspect.getsource(publish_principal_election)
        self.assertIn("_principal_ballot_readiness", publish_source)
        self.assertIn("'SCHEDULED'", publish_source)

    def test_principal_selection_requires_a_declared_hod_winner(self):
        source = inspect.getsource(_principal_eligible_candidates)
        self.assertIn("official_winner.winner_status IN ('WINNER', 'TIED')", source)
        self.assertIn("source_election.branch_id = s.branch_id", source)
        self.assertIn("election_eligible_branches", source)
        self.assertNotIn("legacy_candidate_totals", source)
        self.assertNotIn("legacy_winners", source)

    def test_president_results_are_not_exposed_to_students(self):
        from app import (
            cast_student_vote,
            list_student_elections,
            student_dashboard,
            student_election_results,
            student_voting_history,
        )

        source = inspect.getsource(student_election_results)
        self.assertIn('election[1] == "PRESIDENT"', source)
        self.assertIn("available only to the Principal", source)

        root = Path(__file__).resolve().parents[2]
        student_dashboard = (root / "frontend" / "src" / "StudentDashboard.jsx").read_text(
            encoding="utf-8"
        )
        self.assertIn('election.election_type !== "PRESIDENT"', student_dashboard)

        for endpoint in (
            list_student_elections,
            student_voting_history,
            cast_student_vote,
        ):
            endpoint_source = inspect.getsource(endpoint)
            self.assertIn("college_election_representative_selections", endpoint_source)
            self.assertIn("'PRESIDENT'", endpoint_source)

    def test_hod_results_load_the_first_closed_election_when_opened(self):
        root = Path(__file__).resolve().parents[2]
        hod_dashboard = (root / "frontend" / "src" / "HODDashboard.jsx").read_text(
            encoding="utf-8"
        )
        self.assertIn("const firstClosedElection = nextElections.find(", hod_dashboard)
        self.assertIn("await loadResult(firstClosedElection.id)", hod_dashboard)

    def test_hod_results_can_reach_an_elapsed_open_election(self):
        """The picker must reach the endpoint that atomically closes it."""
        root = Path(__file__).resolve().parents[2]
        hod_dashboard = (root / "frontend" / "src" / "HODDashboard.jsx").read_text(
            encoding="utf-8"
        )
        self.assertIn("function hasFinalResult(election)", hod_dashboard)
        self.assertIn('election?.status !== "OPEN"', hod_dashboard)
        self.assertIn("closed: elections.filter(hasFinalResult)", hod_dashboard)
        self.assertIn("await loadHodElections();", hod_dashboard)

    def test_principal_conduct_status_uses_only_persisted_states(self):
        root = Path(__file__).resolve().parents[2]
        principal_app = (root / "frontend" / "src" / "App.jsx").read_text(
            encoding="utf-8"
        )
        self.assertNotIn('label: "Ready for Publishing"', principal_app)
        self.assertIn('if (status === "SCHEDULED")', principal_app)
        self.assertIn('if (status === "OPEN")', principal_app)
        self.assertIn('if (status === "CLOSED")', principal_app)

    def test_principal_selection_continuation_is_checked_server_side(self):
        source = inspect.getsource(continue_principal_representative_selection)
        self.assertIn("college_election_representative_selections", source)
        self.assertIn("Save at least one official CR/FR winner", source)
        self.assertIn("_principal_eligible_candidates", source)
        self.assertIn("_sync_principal_representative_voter_eligibility", source)

    def test_principal_draft_and_selection_flow_stays_scoped_to_one_draft(self):
        root = Path(__file__).resolve().parents[2]
        principal_app = (root / "frontend" / "src" / "App.jsx").read_text(
            encoding="utf-8"
        )
        candidate_source = inspect.getsource(list_principal_election_candidates)

        # The Drafts section is deliberately not a workflow banner. A saved
        # draft opens its selection workspace directly, where it remains
        # identifiable without making the Principal select it a second time.
        self.assertNotIn("principalWorkflowSteps", principal_app)
        self.assertNotIn("<PrincipalWorkflow", principal_app)
        self.assertIn("Select Students", principal_app)
        self.assertNotIn('htmlFor="representativeElection"', principal_app)
        self.assertIn("continueToPrincipalVoting", principal_app)
        self.assertIn("Save the student selection before continuing to voting.", principal_app)
        self.assertIn("Continue to Conduct Election", principal_app)
        self.assertIn("representatives/continue", principal_app)
        self.assertIn("PRINCIPAL_WORKFLOW_STORAGE_KEY", principal_app)
        self.assertIn("PRINCIPAL_SECTION_STORAGE_KEY", principal_app)
        self.assertIn("`${API_BASE}/auth/session`", principal_app)

        # The candidate workspace exposes the original CR/FR office alongside
        # the preserved source symbol; it never substitutes a new symbol.
        self.assertIn("source_election.election_type", candidate_source)
        self.assertIn('"elected_position": row[12]', candidate_source)

    def test_vote_transaction_rechecks_state_and_audits_without_voter_identity(self):
        source = inspect.getsource(cast_student_vote)
        self.assertIn("FOR SHARE OF s, a, b", source)
        self.assertIn('write_audit_event(cur, "VOTE_RECORDED"', source)
        vote_audit_segment = source.split('write_audit_event(cur, "VOTE_RECORDED"', 1)[1]
        self.assertNotIn("student_id", vote_audit_segment.split("}, election_id)", 1)[0])
        self.assertNotIn("candidate_id", vote_audit_segment.split("}, election_id)", 1)[0])

    def test_bulk_import_uses_row_savepoints_for_partial_duplicate_recovery(self):
        source = inspect.getsource(import_hod_students_bulk)
        self.assertIn("SAVEPOINT", source)
        self.assertIn("psycopg.errors.UniqueViolation", source)

    def test_election_forms_send_the_complete_academic_cohort(self):
        root = Path(__file__).resolve().parents[2]
        hod_dashboard = (root / "frontend" / "src" / "HODDashboard.jsx").read_text(
            encoding="utf-8"
        )
        principal_app = (root / "frontend" / "src" / "App.jsx").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "Academic year<select value={electionForm.academic_year}",
            hod_dashboard,
        )
        self.assertIn(
            "requestBody.academic_year = Number(electionForm.academic_year);",
            hod_dashboard,
        )
        self.assertIn('<option value="CUSTOM">Custom branch election</option>', hod_dashboard)
        self.assertNotIn("All active students in your branch", hod_dashboard)
        self.assertIn("presidentAcademicYear", principal_app)
        self.assertIn(
            "requestBody.academic_year = Number(presidentAcademicYear);",
            principal_app,
        )

    def test_student_dashboard_keeps_available_sections_usable(self):
        source = (
            Path(__file__).resolve().parents[2]
            / "frontend"
            / "src"
            / "StudentDashboard.jsx"
        ).read_text(encoding="utf-8")
        self.assertIn("Promise.allSettled", source)
        self.assertIn("AbortController", source)

    def test_migration_manifest_has_a_tracked_safe_order(self):
        from migrate import MIGRATIONS, pending_migrations

        versions = [migration.version for migration in MIGRATIONS]
        self.assertEqual(
            versions,
            [
                "001_voting_reliability",
                "002_email_management",
                "003_hod_management",
                "004_academic_year_eligibility",
                "005_integrity_symbols_outbox",
                "006_performance_indexes",
                "007_college_election_categories",
                "008_academic_year_index_repair",
                "009_custom_branch_elections",
                "010_custom_branch_election_cohort",
                "011_college_election_workflow",
                "012_hod_representative_election_uniqueness",
            ],
        )
        self.assertEqual(list(pending_migrations({})), list(MIGRATIONS))
        with self.assertRaises(RuntimeError):
            list(pending_migrations({"001_voting_reliability": "incorrect"}))
        with self.assertRaises(RuntimeError):
            list(pending_migrations({
                "001_voting_reliability": MIGRATIONS[0].checksum,
                "003_hod_management": MIGRATIONS[2].checksum,
            }))

    def test_schema_supports_college_election_position_names(self):
        schema = (Path(__file__).resolve().parents[1] / "schema.sql").read_text(
            encoding="utf-8"
        )
        migration = (
            Path(__file__).resolve().parents[1]
            / "college_election_categories_migration.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("position_name VARCHAR(120)", schema)
        self.assertIn("'JOINT_SECRETARY'", schema)
        self.assertIn("ADD COLUMN IF NOT EXISTS position_name", migration)

    def test_password_fields_use_the_shared_accessible_visibility_control(self):
        root = Path(__file__).resolve().parents[2]
        app_source = (root / "frontend" / "src" / "App.jsx").read_text(
            encoding="utf-8"
        )
        password_field = (root / "frontend" / "src" / "PasswordField.jsx").read_text(
            encoding="utf-8"
        )
        self.assertNotIn('type="password"', app_source)
        self.assertEqual(app_source.count("<PasswordField"), 12)
        self.assertIn('type="button"', password_field)
        self.assertIn('aria-label={label}', password_field)
        self.assertIn('isVisible ? "text" : "password"', password_field)

    def test_schema_and_migration_support_branch_custom_elections(self):
        schema = (Path(__file__).resolve().parents[1] / "schema.sql").read_text(
            encoding="utf-8"
        )
        migration = (
            Path(__file__).resolve().parents[1]
            / "custom_branch_elections_migration.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("'CUSTOM'", schema)
        self.assertIn("elections_custom_branch_check", migration)
        self.assertIn("idx_elections_branch_representative_academic_year", migration)

        cohort_migration = (
            Path(__file__).resolve().parents[1]
            / "custom_branch_election_cohort_migration.sql"
        ).read_text(encoding="utf-8")
        self.assertIn("academic_year IS NOT NULL", cohort_migration)

    def test_custom_branch_elections_use_a_cohort_without_annual_cr_fr_limit(self):
        source = inspect.getsource(create_hod_election)
        self.assertIn("if election_type in ANNUAL_REPRESENTATIVE_ELECTION_TYPES", source)
        self.assertIn("valid_custom_election_year", source)
        self.assertIn("s.admission_year = %s", source)
        self.assertIn("s.academic_year = %s", source)
        self.assertNotIn("Custom branch elections cannot be limited", source)

    def test_custom_election_years_match_the_standard_admission_range(self):
        self.assertTrue(valid_custom_election_year(2022))
        self.assertTrue(valid_custom_election_year(2048))
        self.assertFalse(valid_custom_election_year(2021))
        self.assertFalse(valid_custom_election_year(2049))
        self.assertFalse(valid_custom_election_year("2024"))

    def test_temporary_messages_share_one_five_second_timer_per_portal(self):
        root = Path(__file__).resolve().parents[2]
        hook = (root / "frontend" / "src" / "useTemporaryMessageState.js").read_text(
            encoding="utf-8"
        )
        for filename in ("App.jsx", "HODDashboard.jsx", "StudentDashboard.jsx"):
            source = (root / "frontend" / "src" / filename).read_text(
                encoding="utf-8"
            )
            self.assertIn('from "./useTemporaryMessageState"', source)
            self.assertNotIn("clearMessageAfter", source)
        self.assertIn("TEMPORARY_MESSAGE_DURATION_MS = 5000", hook)
        self.assertIn("clearTimer();", hook)
        self.assertIn("window.clearTimeout", hook)

    def test_cr_fr_duplicate_guard_uses_the_admission_batch_not_semester(self):
        root = Path(__file__).resolve().parents[2]
        source = inspect.getsource(create_hod_election)
        schema = (root / "backend" / "schema.sql").read_text(encoding="utf-8")
        migration = (
            root / "backend" / "hod_representative_election_uniqueness_migration.sql"
        ).read_text(encoding="utf-8")
        hod_dashboard = (root / "frontend" / "src" / "HODDashboard.jsx").read_text(
            encoding="utf-8"
        )

        self.assertIn("{branch_id}:{admission_year}:{academic_year}:{election_type}", source)
        self.assertIn("representative_election_exists(", source)
        self.assertIn("uq_elections_branch_admission_academic_representative", schema)
        self.assertIn("(branch_id, admission_year, academic_year, election_type)", migration)
        self.assertNotIn("semester", migration.split("ON elections", 1)[1].split("WHERE", 1)[0])
        self.assertIn("status <> 'CANCELLED'", migration)
        self.assertIn("/elections/availability?", hod_dashboard)
        self.assertIn("electionAvailabilityChecking", hod_dashboard)


if __name__ == "__main__":
    unittest.main()
