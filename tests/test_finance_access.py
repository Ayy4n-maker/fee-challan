import unittest

from app import app, safe_money
from backup import _date_match


class FinanceAndAccessTests(unittest.TestCase):
    def test_safe_money_rejects_invalid_or_negative_values(self):
        self.assertEqual(safe_money("125.50"), 125.5)
        self.assertEqual(safe_money("-10"), 0.0)
        self.assertEqual(safe_money("not-a-number"), 0.0)
        self.assertEqual(safe_money("nan"), 0.0)
        self.assertEqual(safe_money("inf"), 0.0)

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


if __name__ == "__main__":
    unittest.main()
