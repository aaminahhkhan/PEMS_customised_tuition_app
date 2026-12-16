"""Islamiat is for 9th and 1st Year, Pak Studies for 10th and 2nd Year: a test only lists and charges
the subjects a class studies. Fake data only."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class ClassSubjectTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "NOTIF_HISTORY_FILE", str(directory / "hist.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2027, 1, 5)))
        self.enterContext(patch.object(app, "load_classes", return_value=["1st Year", "2nd Year", "Class 9", "Class 10"]))
        self.enterContext(patch.object(app, "send_push_to_family", return_value={"sent": 0}))
        kid = lambda sid, cls: {"id": sid, "name": sid, "class_level": cls, "family_id": "f", "is_active": True,
                                "subjects_mode": "ALL", "selected_subjects": []}
        self.students = [kid("y1", "1st Year"), kid("y2", "2nd Year"), kid("n9", "Class 9"), kid("n10", "Class 10")]
        self.enterContext(patch.object(app, "fetch_all", side_effect=lambda table, params=None: (
            self.students if table == "students" else [{"id": "f", "guardian_name": "Khan", "custom_due_day": 10}], None)))
        self.client = app.app.test_client()

    def create(self, classes, subjects=("Maths", "Islamiat", "Pak Studies"), **extra):
        return self.client.post("/api/test-sessions", json={
            "title": "Mock", "date": "2027-01-20", "classes": classes, "subjects": list(subjects), "compulsory": True, **extra})

    def fee_for(self, sid):
        return next(f for f in self.app.load_test_fees() if f["student_id"] == sid)

    def test_religion_subject_rules(self):
        blocked = self.app._class_blocked_subjects
        self.assertEqual(blocked("1st Year"), {"Pak Studies"})
        self.assertEqual(blocked("Class 9"), {"Pak Studies"})
        self.assertEqual(blocked("Class 10"), {"Islamiat"})
        self.assertEqual(blocked("2nd Year"), {"Islamiat"})
        self.assertEqual(blocked("Class 5"), set())

    def test_session_must_not_have_a_subject_no_chosen_class_takes(self):
        out = self.create(["1st Year"], subjects=["Maths", "Pak Studies"])
        self.assertEqual(out.status_code, 400)
        self.assertIn("Pak Studies", out.get_json()["error"])
        self.assertEqual(self.create(["1st Year", "2nd Year"]).status_code, 201)   # each takes one of them

    def test_each_student_is_charged_only_for_their_class_subjects(self):
        self.create(["1st Year", "2nd Year", "Class 9", "Class 10"])
        for sid, expect in (("y1", "Islamiat"), ("n9", "Islamiat"), ("y2", "Pak Studies"), ("n10", "Pak Studies")):
            subjects = self.fee_for(sid)["subjects"]
            self.assertIn(expect, subjects)
            other = "Pak Studies" if expect == "Islamiat" else "Islamiat"
            self.assertNotIn(other, subjects, sid)

    def test_editing_a_session_applies_the_same_rule(self):
        sid = self.create(["1st Year"], subjects=["Maths", "Islamiat"]).get_json()["session"]["id"]
        bad = self.client.patch(f"/api/test-sessions/{sid}", json={"subjects": ["Maths", "Pak Studies"]})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.patch(f"/api/test-sessions/{sid}", json={"classes": ["1st Year", "2nd Year"],
                                                                 "subjects": ["Maths", "Pak Studies"], "confirm": True})
        self.assertEqual(ok.status_code, 200)

    def test_package_split_for_a_class_leaves_out_the_other_subject(self):
        out = self.create(["1st Year", "2nd Year"], compulsory=False, package_mode="PACKAGES",
                          price_tuition_test=1500, price_test_only=2200).get_json()["session"]
        row = self.app.load_test_sessions()[0]
        first = self.app._session_package_breakdowns(row, "1st Year")["TUITION_TEST"]["lines"]
        second = self.app._session_package_breakdowns(row, "2nd Year")["TUITION_TEST"]["lines"]
        self.assertEqual([l["subject"] for l in first], ["Maths", "Islamiat"])
        self.assertEqual([l["subject"] for l in second], ["Maths", "Pak Studies"])
        self.assertEqual(sum(l["share"] for l in first), 1500)
        # one-class session: the admin card shows that class's split
        one = self.create(["1st Year"], subjects=["Maths", "Islamiat"], compulsory=False, package_mode="PACKAGES",
                          price_tuition_test=1500, price_test_only=2200).get_json()["session"]
        listed = next(r for r in self.client.get("/api/test-sessions").get_json() if r["id"] == one["id"])
        self.assertEqual([l["subject"] for l in listed["package_breakdown"]["TUITION_TEST"]["lines"]], ["Maths", "Islamiat"])

    def test_parent_sees_only_their_class_subjects(self):
        self.create(["1st Year", "2nd Year"])
        family = {"id": "f", "students": [self.students[0]]}
        row = self.app._parent_test_schedule(family, {})[0]
        self.assertEqual(row["subjects"], ["Maths", "Islamiat"])


if __name__ == "__main__":
    unittest.main()
