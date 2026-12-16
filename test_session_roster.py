"""Who gets a test session's fee (include / exclude) and editing a session afterwards.
Paid fees are never touched. Fake data only."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class RosterTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "NOTIF_HISTORY_FILE", str(directory / "hist.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2027, 1, 5)))
        self.enterContext(patch.object(app, "load_classes", return_value=["Class 10", "1st Year", "2nd Year"]))
        self.client = app.app.test_client()
        self.pushes = []
        self.enterContext(patch.object(app, "send_push_to_family", side_effect=lambda *a, **k: self.pushes.append(a) or {"sent": 1, "failed": 0, "no_subscription": 0}))
        kid = lambda sid, name, cls: {"id": sid, "name": name, "class_level": cls, "family_id": "f", "is_active": True,
                                      "subjects_mode": "SPECIFIC", "selected_subjects": ["Maths", "Physics"]}
        self.students = [kid("a", "Aiza", "1st Year"), kid("b", "Bilal", "1st Year"), kid("c", "Chand", "1st Year"),
                         kid("t", "Tenth", "Class 10")]
        self.enterContext(patch.object(app, "fetch_all", side_effect=lambda table, params=None: (
            [s for s in self.students if not (params or {}).get("is_active") or s["is_active"]] if table == "students"
            else [{"id": "f", "guardian_name": "Khan", "custom_due_day": 10}], None)))

    def create(self, **extra):
        body = {"title": "Mock", "date": "2027-01-20", "classes": ["1st Year"], "subjects": ["Maths", "Physics"],
                "compulsory": True, **extra}
        return self.client.post("/api/test-sessions", json=body)

    def roster(self, session_id):
        return {r["student_id"]: r for r in self.client.get(f"/api/test-sessions/{session_id}/roster").get_json()["students"]}

    def fee_students(self):
        return sorted(f["student_id"] for f in self.app.load_test_fees())

    # ---- creating ----
    def test_candidates_are_only_the_chosen_classes(self):
        rows = self.client.get("/api/test-sessions/candidates?classes=1st Year").get_json()
        self.assertEqual([r["student_id"] for r in rows], ["a", "b", "c"])

    def test_ticked_students_get_the_fee_and_unticked_are_excluded(self):
        body = self.create(student_ids=["a", "b"]).get_json()
        self.assertEqual(body["fees_created"], 2)
        self.assertEqual(self.fee_students(), ["a", "b"])
        self.assertEqual(body["session"]["excluded_student_ids"], ["c"])
        roster = self.roster(body["session"]["id"])
        self.assertEqual({k: v["status"] for k, v in roster.items()}, {"a": "fee", "b": "fee", "c": "excluded"})
        self.assertNotIn("t", roster)

    def test_package_test_waits_for_parents_unless_admin_includes_someone(self):
        body = self.create(compulsory=False, package_mode="PACKAGES", price_tuition_test=1350, price_test_only=2200,
                           student_ids=["a"]).get_json()
        self.assertEqual(self.fee_students(), ["a"])
        self.assertNotIn("excluded_student_ids", body["session"])
        self.assertEqual({k: v["status"] for k, v in self.roster(body["session"]["id"]).items()},
                         {"a": "fee", "b": "not_yet", "c": "not_yet"})
        none = self.create(title="Second", compulsory=False, package_mode="PACKAGES", price_tuition_test=1350,
                           price_test_only=2200, student_ids=[]).get_json()
        self.assertEqual(none["fees_created"], 0)

    def test_old_way_without_a_list_still_adds_everyone(self):
        self.assertEqual(self.create().get_json()["fees_created"], 3)

    # ---- later changes ----
    def test_student_who_joins_or_changes_class_later_is_not_included_yet(self):
        sid = self.create(student_ids=["a", "b", "c"]).get_json()["session"]["id"]
        self.students.append({"id": "n", "name": "Newcomer", "class_level": "1st Year", "family_id": "f", "is_active": True})
        self.students[3]["class_level"] = "1st Year"   # Tenth moves up into the test's class
        roster = self.roster(sid)
        self.assertEqual((roster["n"]["status"], roster["t"]["status"]), ("not_yet", "not_yet"))
        done = self.client.post(f"/api/test-sessions/{sid}/roster", json={"include": ["n"]}).get_json()
        self.assertEqual(done["added"], 1)
        self.assertEqual(self.roster(sid)["n"]["status"], "fee")

    def test_include_an_excluded_student_gives_a_fee_and_removes_the_exclusion(self):
        sid = self.create(student_ids=["a"]).get_json()["session"]["id"]
        done = self.client.post(f"/api/test-sessions/{sid}/roster", json={"include": ["c"]}).get_json()
        self.assertEqual((done["added"], done["excluded"]), (1, 1))
        self.assertEqual(self.fee_students(), ["a", "c"])

    def test_excluding_removes_only_unpaid_fees_after_confirmation_and_keeps_paid(self):
        sid = self.create(student_ids=["a", "b", "c"]).get_json()["session"]["id"]
        fees = self.app.load_test_fees()
        paid = next(f for f in fees if f["student_id"] == "b"); paid["status"] = "PAID"
        self.app._fee_store_set("test_fees", fees)
        url = f"/api/test-sessions/{sid}/roster"
        ask = self.client.post(url, json={"exclude": ["a", "b"]})
        self.assertEqual(ask.status_code, 409)
        self.assertEqual((ask.get_json()["needs_confirm"], ask.get_json()["unpaid_fees"]), (True, 1))
        self.assertEqual(self.fee_students(), ["a", "b", "c"])           # nothing changed yet
        done = self.client.post(url, json={"exclude": ["a", "b"], "confirm_remove_unpaid": True}).get_json()
        self.assertEqual((done["removed"], [r["student_id"] for r in done["refused"]]), (1, ["b"]))
        self.assertEqual(self.fee_students(), ["b", "c"])
        self.assertEqual(next(f for f in self.app.load_test_fees() if f["student_id"] == "b")["status"], "PAID")
        self.assertEqual({k: v["status"] for k, v in self.roster(sid).items()}, {"a": "excluded", "b": "fee", "c": "fee"})

    def test_fee_in_a_waiting_payment_cannot_be_excluded(self):
        sid = self.create(student_ids=["a"]).get_json()["session"]["id"]
        fee = self.app.load_test_fees()[0]
        self.app._fee_store_set("combined_online_payments", {"p": {"status": "PENDING", "family_id": "f", "month": "January 2027",
                                "tuition": 0, "charges": [{"id": fee["id"]}]}})
        done = self.client.post(f"/api/test-sessions/{sid}/roster", json={"exclude": ["a"]}).get_json()
        self.assertEqual(len(done["refused"]), 1)
        self.assertEqual(self.fee_students(), ["a"])

    def test_include_refuses_other_classes(self):
        sid = self.create(student_ids=["a"]).get_json()["session"]["id"]
        done = self.client.post(f"/api/test-sessions/{sid}/roster", json={"include": ["t"]}).get_json()
        self.assertEqual((done["added"], [s["student_id"] for s in done["skipped"]]), (0, ["t"]))

    # ---- editing the session ----
    def test_edit_title_date_time_and_new_due_date_apply_to_unpaid_only(self):
        sid = self.create(student_ids=["a", "b"], due_date="2027-01-10").get_json()["session"]["id"]
        fees = self.app.load_test_fees()
        next(f for f in fees if f["student_id"] == "b").update(status="PAID")
        self.app._fee_store_set("test_fees", fees)
        url = f"/api/test-sessions/{sid}"
        ask = self.client.patch(url, json={"title": "January Mock", "due_date": "2027-01-25"})
        self.assertEqual((ask.status_code, ask.get_json()["change_due_date"]), (409, 1))
        done = self.client.patch(url, json={"title": "January Mock", "due_date": "2027-01-25", "date": "2027-01-22",
                                            "time": "5 PM", "confirm": True})
        self.assertEqual(done.status_code, 200, done.get_json())
        by_student = {f["student_id"]: f for f in self.app.load_test_fees()}
        self.assertEqual((by_student["a"]["title"], by_student["a"]["due_date"]), ("January Mock", "2027-01-25"))
        self.assertEqual((by_student["b"]["title"], by_student["b"]["due_date"], by_student["b"]["status"]),
                         ("Mock", "2027-01-10", "PAID"))
        self.assertEqual(self.app.load_test_sessions()[0]["date"], "2027-01-22")

    def test_removing_a_class_asks_then_drops_only_unpaid_fees_of_that_class(self):
        sid = self.create(classes=["1st Year", "Class 10", "2nd Year"], student_ids=["a", "t"]).get_json()["session"]["id"]
        self.students.append({"id": "p", "name": "Paidkid", "class_level": "Class 10", "family_id": "f", "is_active": True,
                              "subjects_mode": "SPECIFIC", "selected_subjects": ["Maths"]})
        self.client.post(f"/api/test-sessions/{sid}/roster", json={"include": ["p"]})
        fees = self.app.load_test_fees()
        next(f for f in fees if f["student_id"] == "p").update(status="PAID")
        self.app._fee_store_set("test_fees", fees)
        url = f"/api/test-sessions/{sid}"
        ask = self.client.patch(url, json={"classes": ["1st Year", "2nd Year"]})
        self.assertEqual((ask.status_code, ask.get_json()["remove_unpaid_fees"]), (409, 1))
        self.assertEqual(self.fee_students(), ["a", "p", "t"])
        done = self.client.patch(url, json={"classes": ["1st Year", "2nd Year"], "confirm": True}).get_json()
        self.assertEqual(done["removed_unpaid_fees"], 1)
        self.assertEqual(self.fee_students(), ["a", "p"])      # Tenth's unpaid fee gone, the paid one kept
        self.assertEqual(self.app.load_test_sessions()[0]["classes"], ["1st Year", "2nd Year"])

    def test_changing_subjects_with_unpaid_fees_asks_and_keeps_amounts(self):
        sid = self.create(student_ids=["a"]).get_json()["session"]["id"]
        amount = self.app.load_test_fees()[0]["amount"]
        url = f"/api/test-sessions/{sid}"
        ask = self.client.patch(url, json={"subjects": ["Maths"]})
        self.assertEqual(ask.status_code, 409)
        self.assertIn("keep their amounts", ask.get_json()["subjects_note"])
        self.assertEqual(self.client.patch(url, json={"subjects": ["Maths"], "confirm": True}).status_code, 200)
        self.assertEqual(self.app.load_test_fees()[0]["amount"], amount)

    def test_edit_rejects_past_dates_and_unknown_classes(self):
        sid = self.create(student_ids=[]).get_json()["session"]["id"]
        url = f"/api/test-sessions/{sid}"
        self.assertEqual(self.client.patch(url, json={"date": "2027-01-01"}).status_code, 400)
        self.assertEqual(self.client.patch(url, json={"classes": ["Nursery"]}).status_code, 400)
        self.assertEqual(self.client.patch(url, json={"due_date": "2027-01-01"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
