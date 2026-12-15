"""Tests for flat-price test-session packages (admin templates, parent packages, tuition-share removal).
Fake data only: no network, temporary store file."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class PackageTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(Path(directory) / "store.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2027, 1, 5)))
        self.enterContext(patch.object(app, "load_classes", return_value=["Class 9", "Class 10", "1st Year"]))
        self.client = app.app.test_client()
        self.enterContext(patch.object(app, "fetch_all", side_effect=self._fetch_all))
        self.students = [
            {"id": "s9", "name": "Ali", "class_level": "Class 10", "family_id": "f1", "selected_subjects": [], "subjects_mode": "ALL"},
            {"id": "s1", "name": "Hira", "class_level": "1st Year", "family_id": "f2", "selected_subjects": [], "subjects_mode": "ALL"},
        ]
        self.families = [{"id": "f1", "guardian_name": "Khan", "custom_due_day": 10},
                         {"id": "f2", "guardian_name": "Rana", "custom_due_day": 10}]

    def open_to_parents(self):
        self.app._fee_store_set("parent_enrollment_options", {"show_packages": True})

    def _fetch_all(self, table, params=None):
        return (self.students if table == "students" else self.families), None

    def create_session(self, **extra):
        body = {"title": "Mock", "date": "2027-01-20", "time": "4 PM", "classes": ["Class 10", "1st Year"],
                "subjects": ["Maths", "Physics", "Chemistry", "Biology"], "package_mode": "PACKAGES",
                "price_tuition_test": 1350, "price_test_only": 2200,
                "bundles": [{"name": "Science", "subjects": ["Maths", "Physics", "Chemistry"], "price": 1000},
                            {"name": "Biology", "subjects": ["Biology"], "price": 500}], "show_to_parents": True, **extra}
        self.open_to_parents()
        with patch.object(self.app, "fetch_all", side_effect=self._fetch_all):
            return self.client.post("/api/test-sessions", json=body)

    def test_session_stores_flat_prices_and_validates_bundles(self):
        response = self.create_session(generate_fees=False)
        self.assertEqual(response.status_code, 201, response.get_json())
        packages = response.get_json()["session"]["packages"]
        self.assertEqual((packages["tuition_test_price"], packages["test_only_price"]), (1350, 2200))
        self.assertEqual([b["price"] for b in packages["bundles"]], [1000, 500])
        bad = self.create_session(bundles=[{"name": "Art", "subjects": ["Drawing"], "price": 100}])
        self.assertEqual(bad.status_code, 400)
        free = self.create_session(bundles=[{"name": "Free", "subjects": ["Maths"], "price": 0}])
        self.assertEqual(free.status_code, 400)

    def test_topup_adds_flat_amount_to_every_tuition_student_only(self):
        response = self.create_session(package_mode="TOPUP", price_tuition_test=500, generate_fees=True)
        self.assertEqual(response.status_code, 201, response.get_json())
        fees = self.app.load_test_fees()
        self.assertEqual(sorted(fee["student_id"] for fee in fees), ["s1", "s9"])
        self.assertEqual({fee["amount"] for fee in fees}, {500})

    def test_parent_sees_packages_picks_bundle_and_admin_approves_with_share_removal(self):
        session_id = self.create_session(generate_fees=False).get_json()["session"]["id"]
        route = "/api/parent/enrollment-request/s9"
        with self.client.session_transaction() as flask_session:
            flask_session["parent_family_id"] = "f1"
        with patch.object(self.app, "_fetch_student_with_family", return_value=self.students[0]):
            view = self.client.get(route).get_json()
            self.assertEqual(view["sessions"][0]["packages"]["test_only_price"], 2200)
            self.assertEqual(self.client.put(route, json={"kind": "TEST_ONLY", "session_id": session_id}).status_code, 400)
            sent = self.client.put(route, json={"kind": "TEST_ONLY", "session_id": session_id, "package": "b1"})
            self.assertEqual(sent.status_code, 200, sent.get_json())
            self.assertEqual(sent.get_json()["request"]["subjects"], ["Maths", "Physics", "Chemistry"])

            family = {"id": "f1", "custom_monthly_fee": 7000, "students": [{"id": "s9"}]}
            body = {"student_id": "s9", "session_id": session_id, "action": "approve", "tuition_share": 3000}
            with patch.object(self.app, "_load_monthly_billing_family", return_value=(family, None, None)):
                self.assertEqual(self.client.post("/api/fee-plan/test-application/review", json={**body, "tuition_share": 9000}).status_code, 400)
                review = self.client.post("/api/fee-plan/test-application/review", json=body)
            self.assertEqual(review.status_code, 200, review.get_json())
            self.assertEqual(review.get_json()["request"]["test_fee"], 1000)
        fee = self.app.load_test_fees()[0]
        self.assertEqual((fee["amount"], fee["subjects"]), (1000, ["Maths", "Physics", "Chemistry"]))
        january = self.app._family_with_approved_tuition({**family, "students": [{"id": "s9", "is_active": True}]}, "January 2027")
        self.assertEqual(january["custom_monthly_fee"], 4000)
        february = self.app._family_with_approved_tuition({**family, "students": [{"id": "s9", "is_active": True}]}, "February 2027")
        self.assertEqual(february["custom_monthly_fee"], 7000)

    def test_tuition_plus_test_uses_member_price_and_first_year_is_allowed(self):
        session_id = self.create_session(generate_fees=False).get_json()["session"]["id"]
        with self.client.session_transaction() as flask_session:
            flask_session["parent_family_id"] = "f2"
        with patch.object(self.app, "_fetch_student_with_family", return_value=self.students[1]):
            route = "/api/parent/enrollment-request/s1"
            sent = self.client.put(route, json={"kind": "TEST_WITH_TUITION", "session_id": session_id, "package": "TUITION_TEST"})
            self.assertEqual(sent.status_code, 200, sent.get_json())
            approve = self.client.post("/api/fee-plan/test-application/review",
                                       json={"student_id": "s1", "session_id": session_id, "action": "approve"})
            self.assertEqual(approve.get_json()["request"]["test_fee"], 1350)

    def test_default_online_charge_is_rs_100(self):
        self.assertEqual(self.app._combined_payment_quote({"balance_due": 4000}, [{"id": "a", "title": "T", "amount": 1350, "status": "PENDING"}], False, 100)["total"], 5450)

    # ----- show / hide -----
    def parent_view(self, student, family_id):
        with self.client.session_transaction() as flask_session:
            flask_session["parent_family_id"] = family_id
        with patch.object(self.app, "_fetch_student_with_family", return_value=student):
            return self.client.get(f"/api/parent/enrollment-request/{student['id']}").get_json()

    def test_packages_are_hidden_until_admin_switches_them_on(self):
        session_id = self.create_session(generate_fees=False, show_to_parents=False).get_json()["session"]["id"]
        self.app._fee_store_set("parent_enrollment_options", {})
        self.assertEqual(self.parent_view(self.students[0], "f1")["sessions"], [])
        self.open_to_parents()  # global switch on, session still off
        self.assertEqual(self.parent_view(self.students[0], "f1")["sessions"], [])
        self.assertEqual(self.client.put(f"/api/test-sessions/{session_id}/packages", json={"show_to_parents": True}).status_code, 200)
        self.assertEqual(len(self.parent_view(self.students[0], "f1")["sessions"]), 1)
        self.app._fee_store_set("parent_enrollment_options", {"show_packages": False})  # global off hides again
        self.assertEqual(self.parent_view(self.students[0], "f1")["sessions"], [])

    def test_new_session_is_hidden_by_default(self):
        body_session = self.create_session(generate_fees=False, show_to_parents=None).get_json()["session"]
        self.assertFalse(body_session["packages"]["show_to_parents"])

    def test_parent_options_accept_partial_and_old_payloads(self):
        self.assertEqual(self.client.put("/api/fee-plan/parent-options", json={"subject_changes": True, "test_applications": False}).status_code, 200)
        saved = self.client.put("/api/fee-plan/parent-options", json={"show_packages": True}).get_json()["options"]
        self.assertEqual(saved, {"subject_changes": True, "test_applications": False, "show_packages": True})
        self.assertEqual(self.client.put("/api/fee-plan/parent-options", json={"show_packages": "yes"}).status_code, 400)
        self.assertEqual(self.client.put("/api/fee-plan/parent-options", json={}).status_code, 400)

    # ----- Science package instead of Biology-only -----
    def science_session(self, **extra):
        return self.create_session(subjects=["Maths", "Physics", "Chemistry", "Biology", "Computer", "English"], generate_fees=False,
                                   bundles=[{"name": "Science test package", "price": 1000,
                                             "subjects": ["Maths", "Physics", "Chemistry", "Biology", "Computer"]}], **extra)

    def test_science_package_charges_only_the_subject_the_student_takes(self):
        computer = {**self.students[0], "subjects_mode": "SPECIFIC", "selected_subjects": ["Maths", "Physics", "Chemistry", "Computer", "English"]}
        biology = {**self.students[1], "subjects_mode": "SPECIFIC", "selected_subjects": ["Maths", "Physics", "Chemistry", "Biology"]}
        session_id = self.science_session().get_json()["session"]["id"]
        seen = self.parent_view(computer, "f1")["sessions"][0]["packages"]["bundles"]
        self.assertEqual(seen[0]["subjects"], ["Maths", "Physics", "Chemistry", "Computer"])
        seen = self.parent_view(biology, "f2")["sessions"][0]["packages"]["bundles"]
        self.assertEqual(seen[0]["subjects"], ["Maths", "Physics", "Chemistry", "Biology"])
        with self.client.session_transaction() as flask_session:
            flask_session["parent_family_id"] = "f1"
        with patch.object(self.app, "_fetch_student_with_family", return_value=computer):
            sent = self.client.put("/api/parent/enrollment-request/s9", json={"kind": "TEST_ONLY", "session_id": session_id, "package": "TEST_ONLY"})
        self.assertEqual(sent.status_code, 200, sent.get_json())
        self.assertNotIn("Biology", sent.get_json()["request"]["subjects"])

    def test_single_subject_bundle_hidden_from_students_of_the_other_choice(self):
        computer = {**self.students[0], "subjects_mode": "SPECIFIC", "selected_subjects": ["Maths", "Computer"]}
        session_id = self.create_session(generate_fees=False).get_json()["session"]["id"]
        names = [b["name"] for b in self.parent_view(computer, "f1")["sessions"][0]["packages"]["bundles"]]
        self.assertEqual(names, ["Science"])
        with patch.object(self.app, "_fetch_student_with_family", return_value=computer):
            picked = self.client.put("/api/parent/enrollment-request/s9", json={"kind": "TEST_ONLY", "session_id": session_id, "package": "b2"})
        self.assertEqual(picked.status_code, 400)

    # ----- editing -----
    def test_admin_edits_packages_without_touching_existing_fees(self):
        session_id = self.create_session(package_mode="PACKAGES", generate_fees=False).get_json()["session"]["id"]
        self.app._fee_store_set("test_fees", [{"id": "old", "session_id": session_id, "student_id": "s9", "amount": 1000, "status": "PAID"}])
        route = f"/api/test-sessions/{session_id}/packages"
        edited = self.client.put(route, json={"price_test_only": 2000, "bundles": [
            {"id": "b1", "name": "Science test package", "subjects": ["Maths", "Physics", "Chemistry", "Biology"], "price": 1200, "show": True},
            {"name": "New one", "subjects": ["Physics"], "price": 300, "show": False}]})
        self.assertEqual(edited.status_code, 200, edited.get_json())
        packages = edited.get_json()["session"]["packages"]
        self.assertEqual(packages["test_only_price"], 2000)
        self.assertEqual(packages["tuition_test_price"], 1350)
        self.assertEqual([(b["id"], b["price"], b["show"]) for b in packages["bundles"]], [("b1", 1200, True), ("b3", 300, False)])
        self.assertEqual(self.app.load_test_fees()[0]["amount"], 1000)
        names = [b["name"] for b in self.parent_view(self.students[0], "f1")["sessions"][0]["packages"]["bundles"]]
        self.assertEqual(names, ["Science test package"])
        self.assertEqual(self.client.put(route, json={"bundles": [{"name": "X", "subjects": ["Art"], "price": 1}]}).status_code, 400)
        self.assertEqual(self.client.put(route, json={"price_test_only": -5}).status_code, 400)
        self.assertEqual(self.client.put("/api/test-sessions/nope/packages", json={}).status_code, 404)
        topup = self.create_session(package_mode="TOPUP", price_tuition_test=500, generate_fees=False).get_json()["session"]["id"]
        self.assertEqual(self.client.put(f"/api/test-sessions/{topup}/packages", json={"show_to_parents": True}).status_code, 400)

    def test_admin_sees_per_subject_split_of_each_package(self):
        self.science_session()
        row = self.client.get("/api/test-sessions").get_json()[0]
        split = row["package_breakdown"]
        science = split["b1"]
        self.assertEqual([l["subject"] for l in science["lines"]], ["Maths", "Physics", "Chemistry", "Computer / Biology"])
        self.assertEqual(sum(l["share"] for l in science["lines"]), 1000)
        self.assertEqual(science["list_total"], 950)  # walk-in list Jan 2027 default: 250 x3 + 200
        self.assertEqual(sum(l["share"] for l in split["TUITION_TEST"]["lines"]), 1350)
        self.assertEqual(sum(l["share"] for l in split["TEST_ONLY"]["lines"]), 2200)

    def test_breakdown_rounding_adds_up(self):
        out = self.app._package_breakdown(1000, ["Maths", "Physics", "Chemistry"], {"Maths": 250, "Physics": 250, "Chemistry": 250}, [])
        self.assertEqual([l["share"] for l in out["lines"]], [333, 333, 334])
        self.assertEqual(self.app._package_breakdown(500, ["Biology"], {}, [])["lines"][0]["share"], 500)


    # ----- full request flow: status, cancel, billing month, notifications -----
    def _send_request(self, session_id, package="TUITION_TEST"):
        with self.client.session_transaction() as flask_session:
            flask_session["parent_family_id"] = "f1"
        return self.client.put("/api/parent/enrollment-request/s9",
                               json={"kind": "TEST_ONLY", "session_id": session_id, "package": package})

    def test_parent_can_cancel_a_pending_request_but_not_a_reviewed_one(self):
        session_id = self.create_session(generate_fees=False).get_json()["session"]["id"]
        with patch.object(self.app, "_fetch_student_with_family", return_value=self.students[0]):
            sent = self._send_request(session_id)
            self.assertEqual(sent.get_json()["package_requests"][0]["status"], "PENDING")
            cancel = self.client.delete(f"/api/parent/enrollment-request/s9?session_id={session_id}")
            self.assertEqual(cancel.status_code, 200, cancel.get_json())
            self.assertEqual(cancel.get_json()["package_requests"], [])
            self.assertEqual(self.client.delete(f"/api/parent/enrollment-request/s9?session_id={session_id}").status_code, 404)
            self._send_request(session_id)
            self.client.post("/api/fee-plan/test-application/review",
                             json={"student_id": "s9", "session_id": session_id, "action": "decline", "note": "Call us"})
            self.assertEqual(self.client.delete(f"/api/parent/enrollment-request/s9?session_id={session_id}").status_code, 409)
            view = self.client.get("/api/parent/enrollment-request/s9").get_json()
        self.assertEqual(view["package_requests"][0]["status"], "DECLINED")
        self.assertEqual(view["package_requests"][0]["decline_note"], "Call us")
        self.assertEqual(self.app.load_test_fees(), [])

    def test_admin_bills_approved_package_this_month_and_parent_is_notified(self):
        session_id = self.create_session(generate_fees=False).get_json()["session"]["id"]
        sent_alerts = []
        self.enterContext(patch.object(self.app, "send_push_to_family",
                                       side_effect=lambda *args, **kwargs: sent_alerts.append(args)))
        with patch.object(self.app, "_fetch_student_with_family", return_value=self.students[0]):
            self._send_request(session_id)
            body = {"student_id": "s9", "session_id": session_id, "action": "approve"}
            self.assertEqual(self.client.post("/api/fee-plan/test-application/review",
                                              json={**body, "billing_month": "2026-12"}).status_code, 400)
            self.assertEqual(self.client.post("/api/fee-plan/test-application/review",
                                              json={**body, "due_date": "2027-01-01"}).status_code, 400)
            review = self.client.post("/api/fee-plan/test-application/review",
                                      json={**body, "billing_month": "2027-01", "due_date": "2027-01-15"})
        self.assertEqual(review.status_code, 200, review.get_json())
        fee = self.app.load_test_fees()[0]
        self.assertEqual((fee["billing_month"], fee["due_date"], fee["amount"]), ("2027-01", "2027-01-15", 1350))
        self.assertEqual(fee["title"], "Mock · Tuition + Test")
        self.assertEqual(review.get_json()["request"]["fee_billing_month"], "2027-01")
        self.assertEqual(len(sent_alerts), 1)
        family_id, title, text = sent_alerts[0][:3]
        self.assertEqual((family_id, title), ("f1", "Test package approved"))
        self.assertIn("Rs. 1,350", text)
        self.assertNotIn("ompulsory", text)

    def test_decline_notifies_parent_and_adds_no_fee(self):
        session_id = self.create_session(generate_fees=False).get_json()["session"]["id"]
        sent_alerts = []
        self.enterContext(patch.object(self.app, "send_push_to_family",
                                       side_effect=lambda *args, **kwargs: sent_alerts.append(args)))
        with patch.object(self.app, "_fetch_student_with_family", return_value=self.students[0]):
            self._send_request(session_id, "b1")
            self.client.post("/api/fee-plan/test-application/review",
                             json={"student_id": "s9", "session_id": session_id, "action": "decline"})
        self.assertEqual(sent_alerts[0][1], "Test package request declined")
        self.assertEqual(self.app.load_test_fees(), [])

    def test_hidden_session_closes_new_requests_but_parent_keeps_status(self):
        session_id = self.create_session(generate_fees=False).get_json()["session"]["id"]
        with patch.object(self.app, "_fetch_student_with_family", return_value=self.students[0]):
            self._send_request(session_id)
            self.client.put(f"/api/test-sessions/{session_id}/packages", json={"show_to_parents": False})
            view = self.client.get("/api/parent/enrollment-request/s9").get_json()
            self.assertEqual(view["sessions"], [])
            self.assertEqual(view["package_requests"][0]["status"], "PENDING")
            self.assertEqual(self._send_request(session_id).status_code, 403)

    def test_parent_picks_some_subjects_and_fee_adds_up_from_the_split(self):
        session_id = self.create_session(generate_fees=False, allow_pick=True).get_json()["session"]["id"]
        row = next(r for r in self.app.load_test_sessions() if r["id"] == session_id)
        split = {line["subject"]: line["share"] for line in self.app._session_package_breakdowns(row)["b1"]["lines"]}
        with patch.object(self.app, "_fetch_student_with_family", return_value=self.students[0]):
            with self.client.session_transaction() as flask_session:
                flask_session["parent_family_id"] = "f1"
            view = self.client.get("/api/parent/enrollment-request/s9").get_json()
            self.assertTrue(view["sessions"][0]["allow_pick"])
            self.assertEqual(self.client.put("/api/parent/enrollment-request/s9", json={
                "kind": "TEST_ONLY", "session_id": session_id, "package": "b1", "subjects": ["Urdu"]}).status_code, 400)
            sent = self.client.put("/api/parent/enrollment-request/s9", json={
                "kind": "TEST_ONLY", "session_id": session_id, "package": "b1", "subjects": ["Maths", "Physics"]})
            self.assertEqual(sent.status_code, 200, sent.get_json())
            self.assertEqual(sent.get_json()["request"]["picked_fee"], split["Maths"] + split["Physics"])
            review = self.client.post("/api/fee-plan/test-application/review",
                                      json={"student_id": "s9", "session_id": session_id, "action": "approve"})
        self.assertEqual(review.get_json()["request"]["test_fee"], split["Maths"] + split["Physics"])
        self.assertEqual(self.app.load_test_fees()[0]["amount"], split["Maths"] + split["Physics"])

    def test_picking_is_off_by_default_and_full_package_keeps_its_price(self):
        session_id = self.create_session(generate_fees=False).get_json()["session"]["id"]
        with patch.object(self.app, "_fetch_student_with_family", return_value=self.students[0]):
            with self.client.session_transaction() as flask_session:
                flask_session["parent_family_id"] = "f1"
            sent = self.client.put("/api/parent/enrollment-request/s9", json={
                "kind": "TEST_ONLY", "session_id": session_id, "package": "b1", "subjects": ["Maths"]})
        self.assertNotIn("picked_fee", sent.get_json()["request"])
        self.assertEqual(sent.get_json()["request"]["subjects"], ["Maths", "Physics", "Chemistry"])

    def test_admin_custom_split_must_add_up_and_is_used(self):
        session_id = self.create_session(generate_fees=False, allow_pick=True).get_json()["session"]["id"]
        bad = self.client.put(f"/api/test-sessions/{session_id}/packages",
                              json={"splits": {"b1": {"Maths": 500, "Physics": 300, "Chemistry": 100}}})
        self.assertEqual(bad.status_code, 400)
        good = self.client.put(f"/api/test-sessions/{session_id}/packages",
                               json={"splits": {"b1": {"Maths": 500, "Physics": 300, "Chemistry": 200}}})
        self.assertEqual(good.status_code, 200, good.get_json())
        lines = good.get_json()["session"]["package_breakdown"]["b1"]["lines"]
        self.assertEqual([line["share"] for line in lines], [500, 300, 200])
        changed = self.client.put(f"/api/test-sessions/{session_id}/packages",
                                  json={"bundles": [{"id": "b1", "name": "Science", "subjects": ["Maths", "Physics", "Chemistry"], "price": 1200}]})
        self.assertNotIn("b1", changed.get_json()["session"]["packages"]["splits"])

    def test_failed_supabase_read_blocks_the_save_so_stored_tests_are_not_wiped(self):
        first = self.create_session(generate_fees=False)
        self.assertEqual(first.status_code, 201, first.get_json())
        stored = self.app.load_test_sessions()
        self.assertEqual(len(stored), 1)

        def kv_read_times_out(key, **kwargs):
            self.app._note_kv_read_failure(key)
            return None

        with patch.object(self.app, "_supabase_kv_enabled", return_value=True), \
             patch.object(self.app, "supabase_kv_get", side_effect=kv_read_times_out), \
             patch.object(self.app, "supabase_kv_set") as kv_write:
            second = self.create_session(generate_fees=False)
        self.assertEqual(second.status_code, 503)
        self.assertNotIn("test_sessions", [call.args[0] for call in kv_write.call_args_list])
        self.assertEqual(self.app.load_test_sessions(), stored)

    def test_save_still_works_when_supabase_says_the_key_is_simply_empty(self):
        saved = {}
        with patch.object(self.app, "_supabase_kv_enabled", return_value=True), \
             patch.object(self.app, "supabase_kv_get", return_value=None), \
             patch.object(self.app, "supabase_kv_set", side_effect=lambda k, v: saved.__setitem__(k, v) or True):
            response = self.create_session(generate_fees=False)
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(len(saved["test_sessions"]), 1)


if __name__ == "__main__":
    unittest.main()
