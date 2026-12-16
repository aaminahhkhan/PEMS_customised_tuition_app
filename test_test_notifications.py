"""Notifications for tests: announcing a test once per family, fee edits worded from the saved fee,
and no stale reminders while a change is waiting. Fake data only."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class TestNotificationTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "NOTIF_HISTORY_FILE", str(directory / "hist.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2027, 1, 5)))
        self.enterContext(patch.object(app, "load_classes", return_value=["1st Year", "Class 10"]))
        self.pushes = []
        self.enterContext(patch.object(app, "send_push_to_family", side_effect=lambda fid, title, body, **k: self.pushes.append((fid, title, body)) or {"sent": 1}))
        kid = lambda sid, fid, cls: {"id": sid, "name": sid.upper(), "class_level": cls, "family_id": fid, "is_active": True,
                                     "subjects_mode": "ALL", "selected_subjects": []}
        self.students = [kid("a1", "fa", "1st Year"), kid("a2", "fa", "1st Year"), kid("b1", "fb", "1st Year"),
                         kid("c1", "fc", "1st Year"), kid("d1", "fd", "Class 10")]
        self.families = [{"id": f, "guardian_name": f, "custom_due_day": 10, "is_active": f != "fc"} for f in ("fa", "fb", "fc", "fd")]
        self.enterContext(patch.object(app, "fetch_all", side_effect=lambda table, params=None: (
            [s for s in self.students if not (params or {}).get("is_active") or s["is_active"]] if table == "students" else self.families, None)))
        self.client = app.app.test_client()

    def create(self, **extra):
        body = {"title": "January Mock", "date": "2027-01-20", "classes": ["1st Year"], "subjects": ["Maths", "Physics"],
                "compulsory": True, **extra}
        return self.client.post("/api/test-sessions", json=body)

    def titles(self):
        return [(fid, title) for fid, title, _ in self.pushes]

    def test_automatic_test_tells_each_family_once_with_the_fee(self):
        self.create()
        told = sorted(fid for fid, _, _ in self.pushes)
        self.assertEqual(told, ["fa", "fb"])                     # fa has two children but one message; fc is deactivated
        body = next(b for fid, _, b in self.pushes if fid == "fa")
        self.assertIn("A1 Rs.", body)
        self.assertIn("A2 Rs.", body)
        self.assertIn("January Mock is on", body)

    def test_excluded_student_family_is_not_told(self):
        self.create(student_ids=["a1", "a2"])
        self.assertEqual(sorted(fid for fid, _, _ in self.pushes), ["fa"])

    def test_notify_off_sends_nothing(self):
        self.create(notify=False)
        self.assertEqual(self.pushes, [])

    def test_hidden_package_test_is_announced_once_when_first_shown(self):
        self.app._fee_store_set("parent_enrollment_options", {"show_packages": True})
        out = self.create(compulsory=False, package_mode="PACKAGES", price_tuition_test=1350, price_test_only=2200,
                          show_to_parents=False).get_json()
        sid = out["session"]["id"]
        self.assertEqual(self.pushes, [])
        show = lambda on: self.client.put(f"/api/test-sessions/{sid}/packages", json={"show_to_parents": on})
        show(True)
        self.assertEqual(sorted(fid for fid, _, _ in self.pushes), ["fa", "fb"])
        self.assertIn("choose your test package", self.pushes[0][2])
        before = len(self.pushes)
        show(False); show(True)                                   # toggling again never repeats it
        self.assertEqual(len(self.pushes), before)
        edit = self.client.patch(f"/api/test-sessions/{sid}", json={"title": "Renamed"})
        self.assertEqual(len(self.pushes), before)
        again = self.client.post(f"/api/test-sessions/{sid}/notify")
        self.assertEqual(again.get_json()["families"], 2)
        self.assertEqual(len(self.pushes), before + 2)

    def test_visible_package_test_is_announced_on_create_if_option_is_on(self):
        self.app._fee_store_set("parent_enrollment_options", {"show_packages": True})
        self.create(compulsory=False, package_mode="PACKAGES", price_tuition_test=1350, price_test_only=2200, show_to_parents=True)
        self.assertEqual(sorted(fid for fid, _, _ in self.pushes), ["fa", "fb"])

    def test_moving_the_date_tells_families_with_fees(self):
        sid = self.create().get_json()["session"]["id"]
        self.pushes.clear()
        self.client.patch(f"/api/test-sessions/{sid}", json={"date": "2027-01-22"})
        self.assertEqual(sorted(fid for fid, _, _ in self.pushes), ["fa", "fb"])
        self.assertIn("22 Jan", self.pushes[0][2])

    def test_fee_edit_is_worded_from_the_saved_fee(self):
        self.create()
        fee = next(f for f in self.app.load_test_fees() if f["student_id"] == "b1")
        self.pushes.clear()
        self.client.patch(f"/api/test-fees/{fee['id']}", json={"amount": 777})
        fid, title, body = self.pushes[-1]
        self.assertEqual((fid, title), ("fb", "Test fee updated"))
        self.assertIn("Rs. 777", body)
        self.assertIn(f"Rs. {int(fee['amount']):,}", body)       # the old amount appears only as "was"
        self.client.patch(f"/api/test-fees/{fee['id']}", json={"status": "WAIVED"})
        self.assertEqual(self.pushes[-1][1], "Test fee removed")
        self.client.patch(f"/api/test-fees/{fee['id']}", json={"status": "PENDING"})
        self.assertEqual(self.pushes[-1][1], "Test fee added")
        self.client.patch(f"/api/test-fees/{fee['id']}", json={"status": "PAID"})
        self.assertEqual(self.pushes[-1][1], "Payment received")
        count = len(self.pushes)
        self.client.patch(f"/api/test-fees/{fee['id']}", json={"status": "PAID"})
        self.assertEqual(len(self.pushes), count)                 # nothing changed, nothing sent

    def test_deleting_an_unpaid_fee_tells_the_family(self):
        self.create()
        fee = next(f for f in self.app.load_test_fees() if f["student_id"] == "b1")
        self.pushes.clear()
        self.client.delete(f"/api/test-fees/{fee['id']}")
        self.assertEqual(self.titles(), [("fb", "Test fee removed")])

    def test_students_sheet_include_tells_the_family(self):
        sid = self.create(student_ids=["a1"]).get_json()["session"]["id"]
        self.pushes.clear()
        self.client.post(f"/api/test-sessions/{sid}/roster", json={"include": ["b1"]})
        self.assertEqual(self.titles(), [("fb", "Test fee added")])

    def test_no_reminder_while_a_request_or_change_is_waiting(self):
        self.create()
        today = date(2027, 1, 18)
        self.assertEqual(sorted(self.app._unpaid_extra_fees_by_family(today)), ["fa", "fb", "fc"])  # reminders skip fc elsewhere
        fee = next(f for f in self.app.load_test_fees() if f["student_id"] == "b1")
        self.app._fee_store_set("test_fee_changes", {fee["id"]: {"status": "PENDING"}})
        self.app._fee_store_set("parent_enrollment_requests", {"a1:test:" + fee["session_id"]: {"session_id": fee["session_id"], "status": "PENDING"}})
        left = self.app._unpaid_extra_fees_by_family(today)
        self.assertEqual(sorted(left), ["fa", "fc"])
        self.assertEqual([f["student_id"] for f in left["fa"]], ["a2"])


if __name__ == "__main__":
    unittest.main()
