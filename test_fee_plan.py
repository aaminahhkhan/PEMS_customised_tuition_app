import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import fee_plan as fp


class MonthlyFeeTests(unittest.TestCase):
    def setUp(self):
        self.plan = fp.default_plan()

    def fee(self, cls, subjects):
        return fp.compute_monthly_fee(self.plan, cls, subjects)

    def test_all_eight_is_capped_at_4500(self):
        r = self.fee("Class 9", ["English", "Urdu", "Maths", "Physics", "Chemistry", "Tarjuma", "Computer", "Islamiat"])
        self.assertEqual((r["raw_total"], r["fee"], r["cap_applied"]), (5200, 4500, True))

    def test_seven_subjects_capped_at_4300(self):
        r = self.fee("Class 10", ["English", "Urdu", "Maths", "Physics", "Chemistry", "Computer", "Pak Studies"])
        self.assertEqual((r["raw_total"], r["fee"]), (4600, 4300))

    def test_seven_including_tarjuma_has_no_cap(self):
        r = self.fee("Class 9", ["English", "Urdu", "Maths", "Physics", "Chemistry", "Computer", "Tarjuma"])
        self.assertEqual((r["fee"], r["cap"]), (4600, None))

    def test_six_subjects_no_cap(self):
        r = self.fee("Class 9", ["Maths", "Physics", "Chemistry", "English", "Computer", "Urdu"])
        self.assertEqual((r["fee"], r["cap_applied"]), (4000, False))

    def test_five_and_three_subjects(self):
        self.assertEqual(self.fee("Class 9", ["Maths", "Physics", "Chemistry", "English", "Computer"])["fee"], 3400)
        self.assertEqual(self.fee("Class 10", ["Maths", "Physics", "Chemistry"])["fee"], 2100)

    def test_religion_subject_depends_on_class(self):
        self.assertFalse(self.fee("Class 9", ["Pak Studies"])["ok"])
        self.assertTrue(self.fee("Class 9", ["Islamiat"])["ok"])
        self.assertFalse(self.fee("Class 10", ["Islamiat"])["ok"])

    def test_computer_and_biology_are_exclusive(self):
        r = self.fee("Class 9", ["Computer", "Biology"])
        self.assertFalse(r["ok"])

    def test_first_and_second_year_not_configured(self):
        for year in ("1st Year", "2nd Year"):
            with self.subTest(year=year):
                r = self.fee(year, ["Maths"])
                self.assertFalse(r["ok"])
                self.assertIn("Settings", r["error"])

    def test_admin_can_configure_first_year(self):
        plan = fp.clean_plan({"classes": {"1st Year": {"rates": {"Maths": 800, "English": "650"}, "caps": {"8": 5000}}}})
        r = fp.compute_monthly_fee(plan, "1st Year", ["Maths", "English"])
        self.assertEqual(r["fee"], 1450)

    def test_empty_selection_rejected(self):
        self.assertFalse(self.fee("Class 9", [])["ok"])


class TestFeeTests(unittest.TestCase):
    def setUp(self):
        self.prices = fp.default_test_prices()

    def test_member_full_set_below_1000_cap(self):
        subs = ["Maths", "Physics", "Chemistry", "English", "Computer", "Urdu", "Islamiat", "Tarjuma"]
        r = fp.compute_test_fee(self.prices, date(2026, 12, 20), "member", subs)
        self.assertEqual((r["raw_total"], r["fee"]), (990, 990))

    def test_before_first_price_list_and_missing_subject_fail(self):
        self.assertFalse(fp.compute_test_fee(self.prices, date(2026, 11, 30), "member", ["Maths"])["ok"])
        self.assertFalse(fp.compute_test_fee(self.prices, date(2026, 12, 1), "member", ["Unknown"])["ok"])

    def test_walkin_costs_more_than_member(self):
        subs = ["Maths", "Physics"]
        member = fp.compute_test_fee(self.prices, date(2026, 12, 20), "member", subs)["fee"]
        walkin = fp.compute_test_fee(self.prices, date(2026, 12, 20), "walkin", subs)["fee"]
        self.assertEqual((member, walkin), (300, 500))

    def test_walkin_cap(self):
        prices = fp.clean_test_prices([{"effective_from": "2026-12-01", "member": {"cap": 100, "rates": {"Maths": 90, "Urdu": 90}},
                                        "walkin": {"cap": 150, "rates": {"Maths": 100, "Urdu": 100}}}])
        self.assertEqual(fp.compute_test_fee(prices, date(2026, 12, 1), "walkin", ["Maths", "Urdu"])["fee"], 150)

    def test_dated_price_lists(self):
        prices = fp.clean_test_prices([
            {"effective_from": "2026-12-01", "member": {"cap": 1000, "rates": {"Maths": 150}}, "walkin": {"cap": 0, "rates": {}}},
            {"effective_from": "2027-01-01", "member": {"cap": 1350, "rates": {"Maths": 200}}, "walkin": {"cap": 0, "rates": {}}},
        ])
        self.assertEqual(fp.compute_test_fee(prices, date(2026, 12, 31), "member", ["Maths"])["fee"], 150)
        self.assertEqual(fp.compute_test_fee(prices, date(2027, 1, 5), "member", ["Maths"])["fee"], 200)

    def test_month_helpers(self):
        self.assertEqual(fp.next_month_key(date(2026, 12, 11)), "2027-01")
        self.assertEqual(fp.month_key(date(2026, 3, 1)), "2026-03")


class FeePlanApiTests(unittest.TestCase):
    def setUp(self):
        import app

        self.module = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(Path(directory) / "fee_plan.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2026, 12, 11)))
        self.client = app.app.test_client()

    def test_settings_start_next_month(self):
        plan = fp.default_plan()
        plan["classes"]["Class 9"]["rates"]["Maths"] = 750
        settings = "/api/fee-plan/settings"
        self.assertEqual(self.client.post(settings, json={"plan": plan, "effective_from": "2026-12"}).status_code, 400)
        self.assertEqual(self.client.post(settings, json={"plan": plan}).status_code, 200)
        self.assertEqual(self.module.load_fee_plan("2026-12")["classes"]["Class 9"]["rates"]["Maths"], 700)
        self.assertEqual(self.module.load_fee_plan("2027-01")["classes"]["Class 9"]["rates"]["Maths"], 750)
        self.assertEqual(self.module.load_fee_plan("2027-01")["classes"]["Class 10"]["rates"]["Maths"], 700)

    def test_new_family_fee_is_calculated_before_insert(self):
        app = self.module
        payload = {
            "guardian_name": "Fixture", "guardian_phone": "03000000000", "password": "Fixture-pass",
            "enrollment_mode": "SUBJECT", "custom_monthly_fee": 42,
            "students": [{
                "name": "New pupil", "class_level": "Class 9",
                "selected_subjects": ["English", "Urdu", "Maths", "Physics", "Chemistry", "Biology", "Islamiat"],
            }],
        }
        posts = []

        def insert(url, *, headers, json):
            posts.append(json)
            return Mock(ok=True, json=lambda: [{**json, "id": f"fixture-{len(posts)}"}])

        with patch.object(app, "check_unique_guardian_phone", return_value=None), \
                patch.object(app, "_sb_post", side_effect=insert), patch.object(app, "_sb_patch") as update:
            invalid = {**payload, "students": [{**payload["students"][0], "class_level": "1st Year"}]}
            self.assertEqual(self.client.post("/api/families", json=invalid).status_code, 400)
            self.assertEqual(posts, [])
            self.assertEqual(self.client.post("/api/families", json=payload).status_code, 201)
        self.assertEqual([row["custom_monthly_fee"] for row in posts], [4300, 4300])
        self.assertEqual(posts[1]["subjects_mode"], "SPECIFIC")
        update.assert_not_called()

    def test_existing_parent_can_save_own_test_choices_without_fee_updates(self):
        app = self.module
        student = {"id": "student", "family_id": "own", "class_level": "Class 9", "custom_monthly_fee": 3100}
        with self.client.session_transaction() as session:
            session["parent_family_id"] = "different-family"
        route = "/api/parent/test-subjects/student"
        with patch.object(app, "_fetch_student_with_family", return_value=student), \
                patch.object(app, "_sb_patch") as update, patch.object(app, "save_fee_invoice") as invoice:
            self.assertEqual(self.client.put(route, json={"test_subjects": ["Maths"]}).status_code, 404)
            with self.client.session_transaction() as session:
                session["parent_family_id"] = "own"
            self.assertEqual(self.client.put(route, json={"test_subjects": ["Computer", "Biology"]}).status_code, 400)
            self.assertEqual(self.client.put(route, json={"test_subjects": ["Maths", "Biology"]}).status_code, 200)
            self.assertEqual(self.client.get(route).get_json()["test_subjects"], ["Maths", "Biology"])
        self.assertEqual(app.load_student_pricing(), {})
        self.assertEqual(student["custom_monthly_fee"], 3100)
        update.assert_not_called()
        invoice.assert_not_called()

    def test_parent_requests_respect_settings_class_and_family(self):
        app = self.module
        route = "/api/parent/enrollment-request/student"
        student = {"id": "student", "name": "Pupil", "family_id": "own", "class_level": "Class 9",
                   "subjects_mode": "SPECIFIC", "selected_subjects": ["Maths"], "custom_monthly_fee": 3100}
        with self.client.session_transaction() as session:
            session["parent_family_id"] = "own"
        with patch.object(app, "_fetch_student_with_family", return_value=student), \
                patch.object(app, "_sb_patch") as update, \
                patch.object(app, "_family_fee_summary_for_month") as summary:
            summary.return_value = ({"status": "PENDING"}, None, None, None)
            closed = self.client.get(route).get_json()
            self.assertEqual(closed["current"], ["Maths"])
            self.assertFalse(closed["options"]["subject_changes"])
            selection = {"kind": "SUBJECTS", "subjects": ["Maths", "English"]}
            self.assertEqual(self.client.put(route, json=selection).status_code, 403)
            self.client.put("/api/fee-plan/parent-options", json={"subject_changes": True, "test_applications": True})
            self.assertEqual(self.client.put(route, json=selection).status_code, 403)
            summary.return_value = ({"status": "PAID"}, None, None, None)
            self.assertEqual(self.client.put(route, json=selection).get_json()["request"]["month"], "2027-01")
            app._fee_store_set("test_sessions", [{"id": "session", "title": "Practice", "date": "2026-12-15",
                                                "classes": ["Class 9"], "subjects": ["Maths"]}])
            test_signup = {"kind": "TEST_ONLY", "session_id": "session", "subjects": ["Maths"]}
            self.assertEqual(self.client.put(route, json=test_signup).status_code, 200)
            view = self.client.get(route).get_json()
            self.assertEqual(view["request"]["kind"], "SUBJECTS")
            self.assertEqual(view["test_requests"]["session"]["kind"], "TEST_ONLY")
            self.assertEqual(student["selected_subjects"], ["Maths"])
            student["class_level"] = "Class 6"
            self.assertEqual(self.client.get(route).status_code, 404)
            student.update(class_level="Class 9", family_id="other")
            self.assertEqual(self.client.get(route).status_code, 404)
        update.assert_not_called()

    def test_admin_subject_approval_changes_only_next_month(self):
        app = self.module
        student = {"id": "pupil", "name": "Pupil", "family_id": "family", "class_level": "Class 9",
                   "custom_monthly_fee": 4500}
        family = {"id": "family", "custom_monthly_fee": 8000,
                  "students": [student, {"id": "sibling", "custom_monthly_fee": 3500}]}
        request = {**student, "student_id": "pupil", "subjects": ["Maths", "English"],
                   "kind": "SUBJECTS", "month": "2027-01"}
        app._fee_store_set("parent_enrollment_requests", {"pupil:2027-01": request})
        with patch.object(app, "_fetch_student_with_family", return_value=student), \
                patch.object(app, "_load_monthly_billing_family", return_value=(family, None, None)), \
                patch.object(app, "_family_fee_summary_for_month", side_effect=[
                    ({"status": "PAID"}, None, None, None), ({"status": "PENDING"}, None, None, None),
                ]), patch.object(app, "_sb_patch") as update, patch.object(app, "save_fee_invoice") as invoice:
            response = self.client.post("/api/fee-plan/parent-options/approve",
                                        json={"student_id": "pupil", "month": "2027-01"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["request"]["monthly_fee"], 1300)
        self.assertEqual(app._family_with_approved_tuition(family, "December 2026")["custom_monthly_fee"], 8000)
        self.assertEqual(app._family_with_approved_tuition(family, "January 2027")["custom_monthly_fee"], 4800)
        self.assertEqual(family["custom_monthly_fee"], 8000)
        self.assertEqual(student["custom_monthly_fee"], 4500)
        update.assert_not_called()
        invoice.assert_not_called()

    def test_combined_payment_approves_tuition_and_test_fees_once(self):
        app = self.module
        app._fee_store_set("test_fees", [
            {"id": "test", "family_id": "family", "title": "Exam", "amount": 990,
             "billing_month": "2026-12", "status": "PENDING"},
            {"id": "later", "family_id": "family", "title": "Future", "amount": 100,
             "billing_month": "2027-01", "status": "PENDING"},
        ])
        with self.client.session_transaction() as session:
            session["parent_family_id"] = "family"
        summary = {"balance_due": 4500, "status": "PENDING", "billing_mode": "FAMILY"}
        method = {"id": "demo", "code": "JAZZCASH", "enabled": True, "account_number": "DEMO", "extra_fee": 200}
        route = "/api/parent/submit-combined-payment"
        body = {"expected_total": 5590, "payment_method_id": "demo", "transaction_ref": "demo-ref"}
        with patch.object(app, "_family_fee_summary_for_month", return_value=(summary, None, None, None)), \
                patch.object(app, "get_cached_academy_settings", return_value=({}, True)), \
                patch.object(app, "load_payment_methods", return_value=[method]), \
                patch.object(app, "save_fee_invoice", return_value=({}, None, None)) as save:
            self.assertEqual(self.client.post(route, json={**body, "expected_total": 5490}).status_code, 409)
            self.assertEqual(self.client.post(route, json=body).status_code, 201)
            self.assertEqual(self.client.post(route, json=body).status_code, 200)
            self.assertEqual(app.load_test_fees()[0]["status"], "PENDING")
            self.assertEqual(self.client.patch("/api/test-fees/test", json={"status": "PAID"}).status_code, 409)
            payment_id = next(iter(app._combined_payments()))
            review = f"/api/fees/combined-payments/{payment_id}"
            for _ in range(2):
                self.assertEqual(self.client.post(review, json={"action": "approve"}).status_code, 200)
            self.assertEqual([row["status"] for row in app.load_test_fees()], ["PAID", "PENDING"])
            save.assert_called_once()
            self.assertEqual(save.call_args.args[3]["base_fee"], 4500)
            self.assertEqual(save.call_args.args[3]["online_surcharge"], 100)

    def test_shared_family_approval_uses_admin_total_from_next_month(self):
        app = self.module
        student = {"id": "pupil", "name": "Pupil", "family_id": "family", "class_level": "Class 9"}
        family = {"id": "family", "custom_monthly_fee": 8000, "students": [student, {"id": "sibling"}]}
        app._fee_store_set("parent_enrollment_requests", {"pupil:2027-01": {
            **student, "student_id": "pupil", "kind": "SUBJECTS", "month": "2027-01", "subjects": ["Maths"],
        }})
        with (
            patch.object(app, "_fetch_student_with_family", return_value=student),
            patch.object(app, "_load_monthly_billing_family", return_value=(family, None, None)),
            patch.object(app, "_family_fee_summary_for_month", return_value=({"status": "PAID"}, None, None, None)),
        ):
            payload = {"student_id": "pupil", "month": "2027-01"}
            path = "/api/fee-plan/parent-options/approve"
            self.assertTrue(self.client.post(path, json=payload).json["needs_family_total"])
            self.assertEqual(self.client.post(path, json={**payload, "family_monthly_fee": 7200}).status_code, 200)
        self.assertEqual(app._family_with_approved_tuition(family, "December 2026")["custom_monthly_fee"], 8000)
        january = app._family_with_approved_tuition(family, "January 2027")
        self.assertEqual(january["custom_monthly_fee"], 7200)
        self.assertEqual(app.family_billing_mode(january), "FAMILY")

    def test_admin_reviews_test_application_and_updates_only_unpaid_fee(self):
        app = self.module
        student = {"id": "pupil", "name": "Pupil", "family_id": "family", "class_level": "Class 9"}
        app._fee_store_set("test_sessions", [{
            "id": "exam", "title": "Exam", "date": "2026-12-15", "classes": ["Class 9"], "subjects": ["Maths", "English"],
        }])
        app._fee_store_set("parent_enrollment_requests", {"pupil:test:exam": {
            **student, "student_id": "pupil", "kind": "TEST_ONLY", "session_id": "exam", "subjects": ["Maths"],
        }})
        fee = {"id": "charge", "student_id": "pupil", "family_id": "family", "session_id": "exam",
               "status": "PAID", "audience": "member", "amount": 270, "subjects": ["Maths", "English"]}
        app._fee_store_set("test_fees", [fee])
        path = "/api/fee-plan/test-application/review"
        payload = {"student_id": "pupil", "session_id": "exam", "action": "approve"}
        with patch.object(app, "_fetch_student_with_family", return_value=student):
            self.assertEqual(self.client.post(path, json=payload).status_code, 409)
            app._fee_store_set("test_fees", [{**fee, "status": "PENDING"}])
            for _ in range(2):
                review = self.client.post(path, json=payload)
                self.assertEqual(review.status_code, 200)
                self.assertEqual(review.json["request"]["test_fee"], 250)
        self.assertEqual(len(app.load_test_fees()), 1)
        self.assertEqual(app.load_test_fees()[0]["subjects"], ["Maths"])

    def test_session_preference_pricing_and_repeat_enrollment(self):
        app = self.module
        app._fee_store_set("test_subject_preferences", {"member": ["Maths"]})
        app._fee_store_set("student_pricing", {"walkin": {"type": "TEST_ONLY"}})
        students = [{"id": sid, "family_id": "family", "class_level": "Class 9"}
                    for sid in ("member", "walkin", "other")]
        session = {"id": "test", "date": "2026-12-15", "title": "Practice",
                   "compulsory": True, "classes": ["Class 9"], "subjects": ["Maths", "Urdu"]}
        families = [{"id": "family", "custom_due_day": 10}]
        with patch.object(app, "fetch_all", side_effect=lambda table, _: (students if table == "students" else families, None)):
            for count in (2, 0):
                rows, error = app._generate_session_fees(session, "2026-12", "2026-12-15",
                                                        ["member", "walkin"], include_compulsory=False)
                self.assertIsNone(error)
                self.assertEqual(len(rows), count)
        self.assertEqual([(r["student_id"], r["amount"]) for r in app.load_test_fees()],
                         [("member", 150), ("walkin", 400)])
        family = {"id": "family", "students": [students[0]]}
        app._fee_store_set("test_sessions", [session])
        self.assertEqual(app._parent_test_schedule(family, {})[0]["id"], "test")
        self.assertEqual(len(self.client.get("/api/test-fees/reminder-preview").get_json()), 0)
        with patch.object(app, "pkt_today", return_value=date(2026, 12, 15)):
            self.assertEqual(len(self.client.get("/api/test-fees/reminder-preview").get_json()), 2)


if __name__ == "__main__":
    unittest.main()
