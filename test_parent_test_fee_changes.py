"""A parent can untick subjects or skip an unpaid test fee; the academy approves. Fake data only."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class TestFeeChangeTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "NOTIF_HISTORY_FILE", str(directory / "hist.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2027, 1, 5)))
        self.enterContext(patch.object(app, "load_classes", return_value=["1st Year"]))
        self.pushes = []
        self.enterContext(patch.object(app, "send_push_to_family", side_effect=lambda *a, **k: self.pushes.append(a) or {"sent": 1}))
        self.student = {"id": "a", "name": "Aiza", "class_level": "1st Year", "family_id": "f", "is_active": True}
        self.enterContext(patch.object(app, "_fetch_student_with_family", side_effect=lambda sid: self.student if sid == "a" else None))
        self.client = app.app.test_client()
        self.parent = app.app.test_client()
        with self.parent.session_transaction() as sess:
            sess["parent_family_id"] = "f"
        self.other = app.app.test_client()
        with self.other.session_transaction() as sess:
            sess["parent_family_id"] = "g"
        app._fee_store_set("test_sessions", [{"id": "s1", "title": "Mock", "date": "2027-01-20", "classes": ["1st Year"],
                                             "subjects": ["Maths", "Physics"], "compulsory": True}])
        app._fee_store_set("test_fees", [{"id": "fee1", "session_id": "s1", "family_id": "f", "student_id": "a",
                                          "student_name": "Aiza", "title": "Mock", "subjects": ["Maths", "Physics"],
                                          "amount": 1000, "billing_month": "2027-01", "due_date": "2027-01-18",
                                          "status": "PENDING", "audience": "member"}])
        self.pricing = {"ok": True, "fee": 600}
        self.enterContext(patch.object(app.fee_plan, "compute_test_fee", side_effect=lambda *a, **k: self.pricing))

    def line(self):
        return self.app._parent_test_fees("f")[0]

    def fee(self):
        return self.app.load_test_fees()[0]

    def ask(self, **body):
        return self.parent.post("/api/parent/test-fee/fee1/change", json=body)

    def test_line_offers_changes_only_while_unpaid(self):
        self.assertTrue(self.line()["can_change"])
        self.assertTrue(self.line()["can_pick_subjects"])
        self.app._fee_store_set("test_fees", [{**self.fee(), "status": "PAID"}])
        self.assertFalse(self.line()["can_change"])
        self.assertEqual(self.ask(action="skip").status_code, 409)

    def test_preview_changes_nothing_and_request_waits_for_the_academy(self):
        preview = self.ask(action="subjects", subjects=["Maths"], preview=True).get_json()
        self.assertEqual((preview["new_amount"], preview["old_amount"]), (600, 1000))
        self.assertEqual(self.app._test_fee_changes(), {})
        done = self.ask(action="subjects", subjects=["Maths"])
        self.assertEqual(done.status_code, 200)
        self.assertEqual(self.fee()["amount"], 1000)          # untouched until approved
        self.assertEqual(self.line()["change_request"]["status"], "PENDING")

    def test_admin_approves_subject_change(self):
        self.ask(action="subjects", subjects=["Maths"])
        out = self.client.post("/api/test-fee-changes/fee1/review", json={"action": "approve"})
        self.assertEqual(out.status_code, 200)
        self.assertEqual((self.fee()["subjects"], self.fee()["amount"], self.fee()["status"]), (["Maths"], 600, "PENDING"))
        self.assertTrue(self.pushes)

    def test_skip_is_waived_not_deleted_and_only_after_approval(self):
        self.ask(action="skip")
        self.assertEqual(self.fee()["status"], "PENDING")
        self.client.post("/api/test-fee-changes/fee1/review", json={"action": "approve"})
        self.assertEqual(len(self.app.load_test_fees()), 1)
        self.assertEqual(self.fee()["status"], "WAIVED")
        self.assertEqual(self.app._parent_test_fees("f"), [])

    def test_decline_keeps_fee_and_tells_parent(self):
        self.ask(action="skip")
        self.client.post("/api/test-fee-changes/fee1/review", json={"action": "decline", "note": "Compulsory"})
        self.assertEqual(self.fee()["status"], "PENDING")
        self.assertEqual(self.line()["change_request"]["status"], "DECLINED")
        self.assertTrue(self.pushes)

    def test_cannot_approve_after_the_fee_was_paid(self):
        self.ask(action="skip")
        self.app._fee_store_set("test_fees", [{**self.fee(), "status": "PAID"}])
        out = self.client.post("/api/test-fee-changes/fee1/review", json={"action": "approve"})
        self.assertEqual(out.status_code, 409)
        self.assertEqual(self.fee()["status"], "PAID")

    def test_fee_in_a_waiting_payment_cannot_be_changed(self):
        self.app._fee_store_set("combined_online_payments", {"p": {"id": "p", "family_id": "f", "status": "PENDING",
                                                                   "charges": [{"id": "fee1"}]}})
        self.assertFalse(self.line()["can_change"])
        self.assertEqual(self.ask(action="skip").status_code, 409)

    def test_parent_can_withdraw_and_cannot_touch_another_family(self):
        self.ask(action="skip")
        self.assertEqual(self.other.post("/api/parent/test-fee/fee1/change", json={"action": "skip"}).status_code, 404)
        self.assertEqual(self.parent.delete("/api/parent/test-fee/fee1/change").status_code, 200)
        self.assertIsNone(self.line()["change_request"])

    def test_bad_requests_are_refused(self):
        self.assertEqual(self.ask(action="subjects", subjects=["Maths", "Physics"]).status_code, 400)
        self.assertEqual(self.ask(action="subjects", subjects=["Biology"]).status_code, 400)
        self.assertEqual(self.ask(action="subjects", subjects=[]).status_code, 400)
        self.assertEqual(self.ask(action="nope").status_code, 400)

    def test_past_test_cannot_be_changed(self):
        self.app._fee_store_set("test_sessions", [{**self.app.load_test_sessions()[0], "date": "2027-01-01"}])
        self.assertFalse(self.line()["can_change"])

    def test_package_session_prices_the_picked_subjects_from_the_split(self):
        session = {**self.app.load_test_sessions()[0], "packages": {"mode": "PACKAGES", "allow_pick": True,
                   "tuition_test_price": 1000, "test_only_price": 1500}}
        self.app._fee_store_set("test_sessions", [session])
        with patch.object(self.app, "_picked_package_fee", return_value=400):
            out = self.ask(action="subjects", subjects=["Maths"], preview=True).get_json()
        self.assertEqual(out["new_amount"], 400)
        session["packages"]["allow_pick"] = False
        self.app._fee_store_set("test_sessions", [session])
        self.assertFalse(self.line()["can_pick_subjects"])
        self.assertEqual(self.ask(action="subjects", subjects=["Maths"]).status_code, 409)
        self.assertEqual(self.ask(action="skip").status_code, 200)


if __name__ == "__main__":
    unittest.main()
