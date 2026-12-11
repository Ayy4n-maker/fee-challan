import unittest
from unittest.mock import patch

from flask import session

from app import app, fee_breakdown, get_user_by_credentials, parse_nonnegative_money, safe_money
from lms_enterprise import in_portfolio, score_percent
from backup import _date_match, _fee_parts
from lms_plus import _staff_can_manage
from werkzeug.security import generate_password_hash


class FinanceAndAccessTests(unittest.TestCase):
    def test_safe_money_rejects_invalid_or_negative_values(self):
        self.assertEqual(safe_money("125.50"), 125.5)
        self.assertEqual(safe_money("-10"), 0.0)
        self.assertEqual(safe_money("not-a-number"), 0.0)
        self.assertEqual(safe_money("nan"), 0.0)
        self.assertEqual(safe_money("inf"), 0.0)

    def test_user_money_parser_rejects_invalid_negative_and_infinite_values(self):
        self.assertEqual(parse_nonnegative_money("125.50"), 125.5)
        self.assertEqual(parse_nonnegative_money(""), 0.0)
        for value in ("-1", "nan", "inf", "not-a-number"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_nonnegative_money(value)

    def test_invalid_student_and_expense_inputs_are_rejected_before_database_access(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        headers = {"Origin": "http://localhost"}
        student_response = client.post(
            "/students/add",
            data={"student_name": "", "monthly_fee": "100"},
            headers=headers,
        )
        self.assertEqual(student_response.status_code, 400)
        expense_response = client.post(
            "/expenses/add",
            data={"category": "General", "amount": "nan"},
            headers=headers,
        )
        self.assertEqual(expense_response.status_code, 400)

    def test_legacy_bulk_fee_breakdown_does_not_double_count(self):
        self.assertEqual(
            fee_breakdown({
                "other_fee": 175,
                "annual_fee": 100,
                "stationery_fee": 50,
            }),
            (25.0, 100.0, 50.0),
        )

    def test_new_fee_breakdown_keeps_each_component_separate(self):
        self.assertEqual(
            fee_breakdown({
                "other_fee": 25,
                "annual_fee": 100,
                "stationery_fee": 50,
                "fee_breakdown_version": 2,
            }),
            (25.0, 100.0, 50.0),
        )

    def test_backup_normalizes_legacy_bulk_fee_fields(self):
        self.assertEqual(
            _fee_parts({
                "other_fee": 175,
                "annual_fee": 100,
                "stationery_fee": 50,
            }),
            (25.0, 100.0, 50.0, 0.0),
        )

    def test_backup_preserves_current_fee_categories(self):
        self.assertEqual(
            _fee_parts({
                "other_fee": 25,
                "annual_fee": 100,
                "stationery_fee": 50,
                "fee_breakdown_version": 2,
            }),
            (25.0, 100.0, 50.0, 0.0),
        )

    def test_monthly_fee_filter_includes_year(self):
        self.assertTrue(_date_match({"fee_month": "January 2026"}, 1, 2026))
        self.assertFalse(_date_match({"fee_month": "January 2025"}, 1, 2026))
        self.assertFalse(_date_match({"fee_month": "February 2026"}, 1, 2026))

    def test_faculty_cannot_open_financial_management_route(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["staff_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        response = client.get("/fee-payments")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/admin-login"))

    def test_faculty_cannot_open_legacy_financial_or_student_admin_pages(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["staff_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        for path in ("/students", "/teachers", "/expenses", "/generate-challan"):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.headers["Location"].endswith("/admin-login"))

    def test_faculty_cannot_run_legacy_bulk_deletions(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["staff_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        for path in ("/students/delete-all", "/teachers/delete-all", "/expenses/delete-all"):
            with self.subTest(path=path):
                response = client.post(path, headers={"Origin": "http://localhost"})
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.headers["Location"].endswith("/admin-login"))

    def test_individual_challan_rejects_malformed_fee_input(self):
        from unittest.mock import patch

        class StudentDocument:
            exists = True
            id = "student-test"
            def to_dict(self):
                return {
                    "portfolio_id": "default_portfolio",
                    "student_name": "Test Student",
                    "monthly_fee": 100,
                }

        class StudentCollection:
            def document(self, _student_id):
                class Ref:
                    def get(self):
                        return StudentDocument()
                return Ref()

        class FakeDB:
            def collection(self, _name):
                return StudentCollection()

        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        with patch("app.get_firestore_db", return_value=FakeDB()):
            response = client.post(
                "/students/generate/student-test",
                data={"tuition_fee": "100", "other_fee": "invalid", "late_fee": "0", "discount": "0"},
                headers={"Origin": "http://localhost"},
            )
        self.assertEqual(response.status_code, 400)

    def test_bulk_challan_rejects_malformed_fee_input(self):
        from unittest.mock import patch

        class FakeDB:
            def collection(self, _name):
                raise AssertionError("Database writes must not start for invalid amounts.")

        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        with patch("app.get_firestore_db", return_value=FakeDB()):
            response = client.post(
                "/students/generate-all",
                data={
                    "fee_date": "2026-12-10",
                    "due_date": "2026-12-20",
                    "other_fee": "not-a-number",
                    "annual_fee": "0",
                    "stationery_fee": "0",
                    "late_fee": "0",
                    "discount": "0",
                },
                headers={"Origin": "http://localhost"},
            )
        self.assertEqual(response.status_code, 400)

    def test_faculty_cannot_submit_bulk_fee_deletion(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["staff_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        response = client.post(
            "/fee-payments/delete-all",
            headers={"Origin": "http://localhost"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/admin-login"))

    def test_cross_origin_post_is_rejected(self):
        client = app.test_client()
        response = client.post(
            "/admin-login",
            data={"username": "ignored", "password": "ignored"},
            headers={"Origin": "https://attacker.example"},
        )
        self.assertEqual(response.status_code, 403)

    def test_lms_plus_logout_clears_every_role(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["staff_logged_in"] = True
            session["student_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        response = client.get("/lms-plus/logout")
        self.assertEqual(response.status_code, 302)
        with client.session_transaction() as session:
            self.assertNotIn("staff_logged_in", session)
            self.assertNotIn("student_logged_in", session)

    def test_enterprise_portfolio_check_blocks_unscoped_cross_tenant_rows(self):
        with app.test_request_context("/"):
            session["portfolio_id"] = "campus_b"
            self.assertTrue(in_portfolio({"portfolio_id": "campus_b"}))
            self.assertFalse(in_portfolio({"portfolio_id": "campus_a"}))
            self.assertFalse(in_portfolio({"portfolio_id": ""}))
            self.assertFalse(in_portfolio({}))

    def test_enterprise_portfolio_check_keeps_legacy_default_rows(self):
        with app.test_request_context("/"):
            session["portfolio_id"] = "default_portfolio"
            self.assertTrue(in_portfolio({"portfolio_id": "default_portfolio"}))
            self.assertTrue(in_portfolio({}))
            self.assertFalse(in_portfolio({"portfolio_id": "campus_b"}))

    def test_enterprise_score_uses_percentage_and_rejects_invalid_marks(self):
        self.assertEqual(score_percent({"marks": 45, "max_marks": 50}), 90.0)
        self.assertEqual(score_percent({"marks": 75}), 75.0)
        self.assertIsNone(score_percent({"marks": 120, "max_marks": 100}))
        self.assertIsNone(score_percent({"marks": "nan", "max_marks": 100}))

    def test_faculty_cannot_create_parent_accounts_or_permissions(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["staff_logged_in"] = True
            session["username"] = "faculty1"
            session["portfolio_id"] = "default_portfolio"
        for feature in ("parents", "permissions"):
            response = client.post(
                f"/lms-plus/{feature}/save",
                data={"username": "attempt", "password": "not-a-real-password"},
                headers={"Origin": "http://localhost"},
            )
            self.assertEqual(response.status_code, 403)

    def test_faculty_cannot_manage_out_of_scope_records_they_created(self):
        from unittest.mock import patch
        with app.test_request_context("/"):
            session["staff_logged_in"] = True
            session["username"] = "faculty1"
            with patch("lms_plus._staff_class_ids", return_value={"class-a"}), \
                 patch("lms_plus._staff_student_ids", return_value={"student-a"}):
                self.assertFalse(_staff_can_manage({
                    "created_by": "faculty1",
                    "class_id": "class-b",
                }))
                self.assertFalse(_staff_can_manage({
                    "created_by": "faculty1",
                    "student_id": "student-b",
                }))
                self.assertTrue(_staff_can_manage({
                    "created_by": "faculty1",
                    "class_id": "class-a",
                }))
                self.assertTrue(_staff_can_manage({
                    "created_by": "faculty1",
                }))

    def test_enterprise_save_rejects_student_outside_active_portfolio(self):
        from unittest.mock import patch

        class MissingDocument:
            exists = False
            def get(self):
                return self

        class FakeCollection:
            def document(self, _doc_id):
                return MissingDocument()

        class FakeDB:
            def collection(self, _name):
                return FakeCollection()

        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["portfolio_id"] = "campus-a"
            session["username"] = "admin1"
        with patch("lms_enterprise.db", return_value=FakeDB()):
            response = client.post(
                "/lms-enterprise/save",
                data={"feature": "feedback", "student_id": "student-from-other-campus", "feedback": "Test"},
                headers={"Origin": "http://localhost"},
            )
        self.assertEqual(response.status_code, 400)

    def test_enterprise_room_capacity_must_be_positive_integer(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        response = client.post(
            "/lms-enterprise/save",
            data={"feature": "rooms", "name": "Room A", "capacity": "0"},
            headers={"Origin": "http://localhost"},
        )
        self.assertEqual(response.status_code, 400)

    def test_student_cannot_attempt_quiz_assigned_to_another_student(self):
        from unittest.mock import patch

        class QuizDocument:
            exists = True
            def to_dict(self):
                return {
                    "portfolio_id": "default_portfolio",
                    "student_id": "student-b",
                    "class_id": "class-a",
                }

        class QuizReference:
            def get(self):
                return QuizDocument()

        class QuizCollection:
            def document(self, _quiz_id):
                return QuizReference()

        class FakeDB:
            def collection(self, _name):
                return QuizCollection()

        client = app.test_client()
        with client.session_transaction() as session:
            session["student_logged_in"] = True
            session["student_user"] = {"student_id": "student-a", "username": "student-a"}
            session["portfolio_id"] = "default_portfolio"
        with patch("lms_plus._docs", return_value=[{
            "id": "student-a", "class_id": "class-a", "portfolio_id": "default_portfolio"
        }]), patch("lms_plus.get_firestore_db", return_value=FakeDB()):
            response = client.post(
                "/lms-plus/quizzes/quiz-1/attempt",
                data={"q_1": "A"},
                headers={"Origin": "http://localhost"},
            )
        self.assertEqual(response.status_code, 403)

    def test_empty_or_oversized_credentials_never_authenticate(self):
        self.assertIsNone(get_user_by_credentials("", "", "admin"))
        self.assertIsNone(get_user_by_credentials("   ", "", "admin"))
        self.assertIsNone(get_user_by_credentials("a" * 151, "password", "admin"))
        self.assertIsNone(get_user_by_credentials("admin", "p" * 129, "admin"))

    def test_bootstrap_credentials_cannot_override_an_existing_disabled_admin(self):
        class FakeDoc:
            id = "disabled-admin"
            def to_dict(self):
                return {
                    "username": "bootstrap-admin",
                    "role": "admin",
                    "is_active": False,
                    "password": generate_password_hash("different-password"),
                }

        class FakeQuery:
            def where(self, *args):
                return self
            def get(self):
                return [FakeDoc()]

        class FakeDB:
            def collection(self, name):
                return FakeQuery()

        with patch("app.get_firestore_db", return_value=FakeDB()), \
             patch("app.ADMIN_USERNAME", "bootstrap-admin"), \
             patch("app.ADMIN_PASSWORD", "bootstrap-secret"):
            self.assertIsNone(
                get_user_by_credentials("bootstrap-admin", "bootstrap-secret", "admin")
            )

    def test_legacy_active_sessions_are_cleaned_of_password_hashes(self):
        client = app.test_client()
        with client.session_transaction() as session:
            session["student_logged_in"] = True
            session["student_user"] = {"student_id": "student1", "password": "old-hash"}
            session["parent_logged_in"] = True
            session["parent_user"] = {"student_id": "student1", "password": "old-hash"}
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        with client.session_transaction() as session:
            self.assertNotIn("password", session["student_user"])
            self.assertNotIn("password", session["parent_user"])

    def test_student_session_does_not_store_password_hash(self):
        class FakeDoc:
            id = "student-user-1"
            def to_dict(self):
                return {
                    "username": "student1",
                    "name": "Student One",
                    "password": generate_password_hash("student-secret"),
                    "role": "student",
                    "student_id": "student-record-1",
                    "portfolio_id": "default_portfolio",
                    "is_active": True,
                }

        class FakeQuery:
            def where(self, *args):
                return self
            def get(self):
                return [FakeDoc()]

        class FakeDB:
            def collection(self, name):
                return FakeQuery()

        client = app.test_client()
        with patch("lms_portal.get_firestore_db", return_value=FakeDB()):
            response = client.post(
                "/student-login",
                data={"username": "student1", "password": "student-secret"},
                headers={"Origin": "http://localhost"},
            )
        self.assertEqual(response.status_code, 302)
        with client.session_transaction() as session:
            self.assertNotIn("password", session["student_user"])

    def test_parent_session_does_not_store_password_hash(self):
        class FakeDoc:
            id = "parent-user-1"
            def to_dict(self):
                return {
                    "username": "parent1",
                    "parent_name": "Parent One",
                    "password": generate_password_hash("parent-secret"),
                    "student_id": "student-record-1",
                    "portfolio_id": "default_portfolio",
                    "is_active": True,
                }

        class FakeQuery:
            def where(self, *args):
                return self
            def get(self):
                return [FakeDoc()]

        class FakeDB:
            def collection(self, name):
                return FakeQuery()

        client = app.test_client()
        with patch("lms_plus.get_firestore_db", return_value=FakeDB()):
            response = client.post(
                "/parent-login",
                data={"username": "parent1", "password": "parent-secret"},
                headers={"Origin": "http://localhost"},
            )
        self.assertEqual(response.status_code, 302)
        with client.session_transaction() as session:
            self.assertNotIn("password", session["parent_user"])

    def test_parent_password_hash_is_not_rendered_in_admin_parent_table(self):
        stored_hash = generate_password_hash("parent-secret")
        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        with patch("lms_plus._docs", return_value=[{
            "id": "parent1",
            "username": "parent1",
            "parent_name": "Parent One",
            "password": stored_hash,
            "student_id": "student1",
        }]):
            response = client.get("/lms-plus/parents")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(stored_hash.encode(), response.data)
        self.assertIn(b"Parent One", response.data)

    def test_parent_password_hash_is_not_written_to_audit_detail(self):
        from unittest.mock import patch

        class EmptyCollection:
            def get(self):
                return []

        class FakeDB:
            def collection(self, _name):
                return EmptyCollection()

        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
            session["username"] = "admin1"
        captured = {}
        def capture_audit(action, target="", detail=""):
            captured["detail"] = detail
        with patch("lms_plus._docs", side_effect=lambda name: [{
            "id": "student1", "student_name": "Student One", "portfolio_id": "default_portfolio"
        }] if name == "students" else []), \
             patch("lms_plus.get_firestore_db", return_value=FakeDB()), \
             patch("lms_plus._add"), \
             patch("lms_plus._audit", side_effect=capture_audit):
            response = client.post(
                "/lms-plus/parents/save",
                data={
                    "parent_name": "Parent One",
                    "username": "parent1",
                    "student_id": "student1",
                    "password": "parent-secret",
                },
                headers={"Origin": "http://localhost"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(captured["detail"], "Created parents record")
        self.assertNotIn("parent-secret", captured["detail"])

    def test_legacy_password_material_is_redacted_from_both_audit_pages(self):
        from unittest.mock import patch
        legacy_detail = "{'username': 'parent1', 'password': 'old-password-hash'}"
        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_logged_in"] = True
            session["portfolio_id"] = "default_portfolio"
        with patch("lms_plus._docs", return_value=[{"id": "log1", "detail": legacy_detail}]):
            plus_response = client.get("/lms-plus/audit")
        with patch("lms_enterprise.docs", return_value=[{"id": "log1", "details": legacy_detail}]):
            enterprise_response = client.get("/lms-enterprise/audit")
        self.assertEqual(plus_response.status_code, 200)
        self.assertEqual(enterprise_response.status_code, 200)
        self.assertNotIn(b"old-password-hash", plus_response.data)
        self.assertNotIn(b"old-password-hash", enterprise_response.data)
        self.assertIn(b"sensitive details redacted", plus_response.data)
        self.assertIn(b"sensitive details redacted", enterprise_response.data)


if __name__ == "__main__":
    unittest.main()
