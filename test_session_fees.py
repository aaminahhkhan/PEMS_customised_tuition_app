"""A test session's fees: one student who cannot be priced must not block everyone else's fee,
and the admin is told who got no fee and why. Fake data only."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class SessionFeeTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2027, 1, 5)))
        self.enterContext(patch.object(app, "load_classes", return_value=["Class 10", "1st Year"]))
        self.client = app.app.test_client()
        kid = lambda sid, name, cls, mode="ALL", chosen=(): {"id": sid, "name": name, "class_level": cls, "family_id": "f",
                                                             "subjects_mode": mode, "selected_subjects": list(chosen), "is_active": True}
        self.students = [kid("x", "Tenth", "Class 10", "SPECIFIC", ["Maths"]), kid("a", "Moved", "1st Year"),                                   # changed class, no subjects set
                         kid("b", "Sara", "1st Year", "SPECIFIC", ["Maths", "Physics"]),
                         kid("c", "Hina", "1st Year", "SPECIFIC", ["Maths", "Computer"])]
        self.enterContext(patch.object(app, "fetch_all", side_effect=lambda table, _=None: (
            self.students if table == "students" else [{"id": "f", "guardian_name": "Khan", "custom_due_day": 10}], None)))

    def create(self, **extra):
        return self.client.post("/api/test-sessions", json={
            "title": "Mock", "date": "2027-01-20", "time": "4 PM", "classes": ["1st Year"], "compulsory": True,
            "subjects": ["Maths", "Computer", "Biology"], **extra})

    def test_students_who_cannot_be_priced_are_listed_and_the_rest_still_get_a_fee(self):
        body = self.create().get_json()
        self.assertNotIn("warning", body)
        self.assertEqual(body["fees_created"], 2)
        fees = {fee["student_id"]: fee for fee in self.app.load_test_fees()}
        self.assertEqual(sorted(fees), ["b", "c"])   # the Class 10 student is not part of a 1st Year test
        self.assertEqual(fees["b"]["subjects"], ["Maths"])
        skipped = {row["student_id"]: row for row in body["skipped"]}
        self.assertEqual(list(skipped), ["a"])
        self.assertIn("Computer / Biology", skipped["a"]["reason"])

    def test_subject_without_a_test_price_is_reported_not_silent(self):
        body = self.create(subjects=["Maths", "Accounts"]).get_json()
        reasons = {row["name"]: row["reason"] for row in body["skipped"]}
        self.assertEqual(body["fees_created"], 2)
        self.assertEqual(sorted(reasons), ["Moved"])
        self.assertIn("test rates", reasons["Moved"])

    def test_optional_session_adds_no_fee_until_students_are_added(self):
        body = self.create(compulsory=False, generate_fees=False).get_json()
        self.assertEqual(body["fees_created"], 0)
        self.assertEqual(self.app.load_test_fees(), [])
        added = self.client.post(f"/api/test-sessions/{body['session']['id']}/fees", json={"student_ids": ["b", "a"]}).get_json()
        self.assertEqual(added["fees_created"], 1)
        self.assertEqual([row["student_id"] for row in added["skipped"]], ["a"])

    def test_add_students_refuses_students_outside_the_tests_classes_and_says_so(self):
        body = self.create(compulsory=False, generate_fees=False).get_json()
        added = self.client.post(f"/api/test-sessions/{body['session']['id']}/fees",
                                 json={"student_ids": ["x", "b"]}).get_json()
        self.assertEqual(added["fees_created"], 1)
        self.assertEqual([row["student_id"] for row in self.app.load_test_fees()], ["b"])
        wrong = {row["student_id"]: row["reason"] for row in added["skipped"]}
        self.assertEqual(list(wrong), ["x"])
        self.assertIn("Class 10", wrong["x"])
        self.assertIn("1st Year", wrong["x"])
        # Only wrong-class students picked: a clear error, not a quiet "0 added".
        only_wrong = self.client.post(f"/api/test-sessions/{body['session']['id']}/fees", json={"student_ids": ["x"]})
        self.assertEqual(only_wrong.status_code, 400)
        self.assertIn("1st Year", only_wrong.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
