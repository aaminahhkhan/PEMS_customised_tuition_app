import json
import base64
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import app


def response(payload, ok=True, status_code=200):
    return Mock(ok=ok, status_code=status_code, json=lambda: payload, text="upstream error")


VALID_PUSH_KEYS = {
    "p256dh": base64.urlsafe_b64encode(b"\x04" + b"\x01" * 64).rstrip(b"=").decode("ascii"),
    "auth": base64.urlsafe_b64encode(b"\x02" * 16).rstrip(b"=").decode("ascii"),
}


class AcademyApiTests(unittest.TestCase):
    def setUp(self):
        app.app.config["TESTING"] = True
        self.client = app.app.test_client()
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._file_patchers = [
            patch.object(app, "NOTIF_HISTORY_FILE", str(Path(self._tmp_dir.name) / "notifications_history.json")),
            patch.object(app, "PARENT_ACTIVITY_FILE", str(Path(self._tmp_dir.name) / "parent_activity.json")),
            patch.object(app, "PUSH_SUBS_FILE", str(Path(self._tmp_dir.name) / "push_subscriptions.json")),
            patch.object(app, "FEE_REMINDER_LOG_FILE", str(Path(self._tmp_dir.name) / "fee_reminder_log.json")),
            patch.object(app, "FEE_STORE_FILE", str(Path(self._tmp_dir.name) / "fee_plan_store.json")),
        ]
        for p in self._file_patchers:
            p.start()

    def tearDown(self):
        for p in self._file_patchers:
            p.stop()
        self._tmp_dir.cleanup()

    def test_sunday_schedule_rejects_non_sunday_and_persists_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "SUNDAY_SCHEDULE_FILE", str(Path(directory) / "schedule.json")):
                invalid = self.client.post(
                    "/api/sunday-schedule",
                    json={"date": "2026-11-30", "classes": ["Class 7"]},
                )
                self.assertEqual(invalid.status_code, 400)

                created = self.client.post(
                    "/api/sunday-schedule",
                    json={"date": "2026-12-06", "classes": ["Class 7", "Nursery"], "note": "Exam"},
                )
                self.assertEqual(created.status_code, 201)
                self.assertEqual(created.get_json()["classes"], ["Class 7", "Nursery"])
                self.assertEqual(
                    self.client.get("/api/sunday-schedule?date=2026-12-06").get_json(),
                    [created.get_json()],
                )

                removed = self.client.delete("/api/sunday-schedule", json={"id": "2026-12-06"})
                self.assertEqual(removed.status_code, 200)
                self.assertEqual(self.client.get("/api/sunday-schedule").get_json(), [])
                Path(app.SUNDAY_SCHEDULE_FILE).write_text("{invalid", encoding="utf-8")
                with self.assertLogs(level="ERROR"):
                    unreadable = self.client.get("/api/sunday-schedule")
                self.assertEqual(unreadable.status_code, 500)
                self.assertIn("could not be read", unreadable.get_json()["error"])

    def test_attendance_includes_all_students_on_weekdays_and_only_scheduled_sunday_classes(self):
        students = [
            {"id": "n", "name": "Student N", "class_level": "Nursery", "hall_name": "Hall 1", "families": {}},
            {"id": "s7", "name": "Student 7", "class_level": "Class 7", "hall_name": "Hall 2", "families": {}},
            {"id": "s8", "name": "Student 8", "class_level": "Class 8", "hall_name": "Hall 1", "families": {}},
        ]

        def supabase_get(url, **kwargs):
            self.assertIn("headers", kwargs)
            return response(students if "/students?" in url else [])

        with tempfile.TemporaryDirectory() as directory:
            schedule_path = Path(directory) / "schedule.json"
            with patch.object(app, "SUNDAY_SCHEDULE_FILE", str(schedule_path)):
                with patch.object(app.requests, "get", side_effect=supabase_get):
                    weekday = self.client.get("/api/attendance?date=2026-11-30").get_json()
                    self.assertEqual({student["student_id"] for student in weekday}, {"n", "s7", "s8"})
                    self.assertEqual(self.client.get("/api/attendance?date=2026-12-06").get_json(), [])

                    schedule_path.write_text(
                        json.dumps([{"id": "2026-12-06", "date": "2026-12-06", "classes": ["Class 7"]}]),
                        encoding="utf-8",
                    )
                    sunday = self.client.get("/api/attendance?date=2026-12-06").get_json()
                    self.assertEqual([student["student_id"] for student in sunday], ["s7"])

    def test_overdue_mode_can_be_switched_off_and_on_uses_current_month(self):
        family = {"custom_monthly_fee": 1000, "custom_due_day": 10}
        invoice = {"month_year": "January 2026", "status": "PENDING"}
        today = date(2026, 1, 11)
        with patch.object(app, "OVERDUE_MODE_ENABLED", False):
            self.assertFalse(app.is_fee_overdue(family, invoice, today))

        with patch.object(app, "OVERDUE_MODE_ENABLED", True):
            self.assertTrue(app.is_fee_overdue(family, invoice, today))
            self.assertTrue(app.is_fee_overdue(family, None, today, month_name="January 2026"))
            self.assertFalse(app.is_fee_overdue(family, {**invoice, "status": "VERIFICATION_PENDING"}, today))
            self.assertFalse(app.is_fee_overdue(family, None, date(2026, 1, 10), month_name="January 2026"))
            self.assertFalse(app.is_fee_overdue(family, {**invoice, "status": "PAID"}, today))
            self.assertFalse(app.is_fee_overdue({"custom_monthly_fee": 0, "custom_due_day": 1}, invoice, today))
            self.assertFalse(app.is_fee_overdue(family, invoice, date(2026, 2, 1)))

    def test_fee_ledger_reports_no_overdue_while_mode_is_switched_off(self):
        current_month = date.today().strftime("%B %Y")

        def supabase_get(url, **kwargs):
            self.assertIn("headers", kwargs)
            if "academy_settings" in url:
                return response([{"online_extra_fee": 200}])
            if "fee_invoices" in url:
                return response([{"family_id": "family-1", "month_year": current_month, "status": "PENDING"}])
            return response([{
                "id": "family-1",
                "guardian_name": "Test family",
                "guardian_phone": "03000000000",
                "custom_monthly_fee": 1000,
                "custom_due_day": 1,
                "students": [],
            }])

        with patch.object(app, "OVERDUE_MODE_ENABLED", False), patch.object(app.requests, "get", side_effect=supabase_get):
            result = self.client.get("/api/fees").get_json()
        self.assertEqual(result["defaulters"], [])
        self.assertFalse(result["fees"][0]["is_overdue"])

    def test_parent_billing_hides_inactive_students_and_can_report_no_overdue(self):
        family = {
            "id": "family-1",
            "guardian_phone": "03000000000",
            "guardian_name": "Test family",
            "password": "654321",
            "custom_monthly_fee": 1000,
            "custom_due_day": 1,
            "students": [
                {"id": "active", "is_active": True},
                {"id": "inactive", "is_active": False},
            ],
        }

        def supabase_get(url, **kwargs):
            self.assertIn("headers", kwargs)
            if "/families?" in url:
                return response([family])
            if "academy_settings" in url:
                return response([{"online_extra_fee": 200}])
            return response([])

        with patch.object(app, "OVERDUE_MODE_ENABLED", False), patch.object(app.requests, "get", side_effect=supabase_get):
            result = self.client.post(
                "/api/parent/login",
                json={"phone": "03000000000", "password": "654321"},
            )
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.get_json()["fee_info"]["is_overdue"])
        self.assertEqual([student["id"] for student in result.get_json()["students"]], ["active"])

    def test_new_family_and_student_are_created_with_shared_password(self):
        with patch.object(app.requests, "get", return_value=response([])), patch.object(
            app.requests,
            "post",
            side_effect=[
                response([{"id": "family-1", "guardian_name": "Test family"}]),
                response([{"id": "student-1"}]),
            ],
        ) as post_request:
            result = self.client.post(
                "/api/families",
                json={
                    "guardian_name": "Test family",
                    "guardian_phone": "03000000001",
                    "custom_monthly_fee": 1000,
                    "custom_due_day": 31,
                    "student_name": "Test student",
                    "class_level": "Nursery",
                },
            )
        self.assertEqual(result.status_code, 201)
        self.assertEqual(post_request.call_count, 2)
        family_payload = post_request.call_args_list[0].kwargs["json"]
        student_payload = post_request.call_args_list[1].kwargs["json"]
        self.assertEqual(family_payload["password"], student_payload["password"])
        self.assertEqual(student_payload["class_level"], "Nursery")

    def test_new_sibling_inherits_family_password(self):
        with patch.object(
            app.requests,
            "get",
            return_value=response([{"password": "654321"}]),
        ), patch.object(app.requests, "post", return_value=response([{"id": "student-2"}])) as post_request:
            result = self.client.post(
                "/api/students",
                json={
                    "family_id": "family-1",
                    "name": "New sibling",
                    "class_level": "Class 1",
                },
            )
        self.assertEqual(result.status_code, 201)
        self.assertEqual(post_request.call_args.kwargs["json"]["password"], "654321")

    def test_dashboard_write_endpoints_validate_and_forward_payloads(self):
        created_response = response([{"id": "created"}])
        post_results = [
            response([]),
            created_response,
            created_response,
            response([]),
        ]
        with patch.object(app.requests, "post", side_effect=post_results) as post_request, patch.object(
            app.requests, "patch", return_value=response([])
        ) as patch_request:
            attendance = self.client.post(
                "/api/attendance?date=2026-11-30",
                json={"records": [{"student_id": "student-1", "status": "PRESENT"}]},
            )
            announcement = self.client.post(
                "/api/announcements",
                json={"title": "Notice", "message": "Test message", "target_class": "Nursery"},
            )
            quiz = self.client.post(
                "/api/quizzes",
                json={
                    "title": "Test quiz",
                    "class_level": "Nursery",
                    "subject": "Math",
                    "total_marks": 20,
                    "quiz_date": "2026-11-30",
                },
            )
            scores = self.client.post(
                "/api/quizzes/quiz-1/scores",
                json={"scores": [{"student_id": "student-1", "marks_obtained": 10}]},
            )
            settings = self.client.post(
                "/api/settings",
                json={
                    "online_extra_fee": 200,
                    "jazzcash_title": "Academy",
                    "jazzcash_number": "03000000000",
                    "easypaisa_title": "Academy",
                    "easypaisa_number": "03000000001",
                },
            )

        self.assertEqual([attendance.status_code, announcement.status_code, quiz.status_code, scores.status_code, settings.status_code], [200, 201, 201, 200, 200])
        self.assertEqual(post_request.call_count, 4)
        self.assertEqual(patch_request.call_count, 1)

    def test_attendance_draft_stays_unpublished_until_explicit_save(self):
        with patch.object(app, "_sb_get", return_value=response([])), patch.object(
            app.requests,
            "post",
            side_effect=[response([]), response([])],
        ) as post_request:
            draft = self.client.post(
                "/api/attendance?date=2026-11-30",
                json={
                    "draft": True,
                    "marked_by": "Teacher A",
                    "records": [{"student_id": "student-1", "status": "ABSENT"}],
                },
            )

            self.assertEqual(draft.status_code, 200)
            draft_row = post_request.call_args_list[0].kwargs["json"][0]
            self.assertTrue(draft_row["marked_by"].startswith("[DRAFT]"))
            self.assertIsNone(app.normalize_attendance_row_for_parent(draft_row))

            saved = self.client.post(
                "/api/attendance?date=2026-11-30",
                json={
                    "draft": False,
                    "marked_by": "Teacher A",
                    "records": [{"student_id": "student-1", "status": "ABSENT"}],
                },
            )

        self.assertEqual(saved.status_code, 200)
        saved_row = post_request.call_args_list[1].kwargs["json"][0]
        self.assertEqual(saved_row["marked_by"], "Teacher A")
        self.assertEqual(app.normalize_attendance_row_for_parent(saved_row)["status"], "ABSENT")

    def test_parent_student_details_hides_drafts_and_keeps_published_status(self):
        student = {
            "id": "student-1",
            "family_id": "family-1",
            "name": "Student One",
            "class_level": "Nursery",
            "families": {},
        }
        attendance_rows = [
            {
                "student_id": "student-1",
                "attendance_date": "2026-11-30",
                "status": "ABSENT",
                "marked_by": "[DRAFT] Teacher A",
            },
            {
                "student_id": "student-1",
                "attendance_date": "2026-11-29",
                "status": "ABSENT",
                "marked_by": "[DRAFT:PRESENT] Teacher A",
            },
            {
                "student_id": "student-1",
                "attendance_date": "2026-11-28",
                "status": "ABSENT",
                "marked_by": "Teacher A",
            },
        ]

        def supabase_get(url, **kwargs):
            if "/students?id=eq.student-1" in url:
                return response([student])
            if "/attendance?" in url:
                return response(attendance_rows)
            return response([])

        with patch.object(app, "_sb_get", side_effect=supabase_get), patch.object(
            app, "_cache_get", return_value=None
        ):
            result = self.client.get("/api/student/student-1/details")

        self.assertEqual(result.status_code, 200)
        records = result.get_json()["attendance"]
        self.assertEqual([row["attendance_date"] for row in records], ["2026-11-29", "2026-11-28"])
        self.assertEqual([row["status"] for row in records], ["PRESENT", "ABSENT"])

    def test_parent_notification_history_does_not_report_draft_absence(self):
        today = app.pkt_today().isoformat()
        attendance_rows = [
            {
                "id": "draft-absent",
                "student_id": "student-1",
                "attendance_date": today,
                "status": "ABSENT",
                "marked_by": "[DRAFT] Teacher A",
            },
            {
                "id": "saved-absent",
                "student_id": "student-1",
                "attendance_date": today,
                "status": "ABSENT",
                "marked_by": "Teacher A",
            },
        ]

        def supabase_get(url, **kwargs):
            if "/students" in url:
                return response([{"id": "student-1", "name": "Student One", "class_level": "Nursery"}])
            if "/attendance" in url:
                return response(attendance_rows)
            return response([])

        with patch.object(app, "_sb_get", side_effect=supabase_get):
            result = self.client.get("/api/parent/notifications?family_id=family-1")

        self.assertEqual(result.status_code, 200)
        notifications = result.get_json()["notifications"]
        absent_notifications = [item for item in notifications if item["kind"] == "absent"]
        self.assertEqual(len(absent_notifications), 1)
        self.assertIn("saved-absent", absent_notifications[0]["id"])

    def test_custom_online_fee_is_saved_and_added_to_parent_payment_total(self):
        family = {
            "id": "family-1",
            "guardian_name": "Test family",
            "guardian_phone": "03000000000",
            "password": "654321",
            "custom_monthly_fee": 1200,
            "custom_due_day": 10,
            "students": [{"id": "student-1", "name": "Student", "class_level": "Nursery", "is_active": True}],
        }
        settings = {"online_extra_fee": 675}

        with patch.object(app.requests, "patch", return_value=response([settings])) as save_request:
            negative = self.client.post("/api/settings", json={"online_extra_fee": -1})
            invalid = self.client.post("/api/settings", json={"online_extra_fee": "not a number"})
            saved = self.client.post("/api/settings", json={"online_extra_fee": 675})

        self.assertEqual(negative.status_code, 400)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(save_request.call_args.kwargs["json"]["online_extra_fee"], 675)

        def supabase_get(url, **kwargs):
            self.assertIn("headers", kwargs)
            if "academy_settings" in url:
                return response([settings])
            if "fee_invoices" in url:
                return response([])
            if "announcements" in url:
                return response([])
            if "families" in url:
                return response([family])
            self.fail(f"Unexpected Supabase request: {url}")

        with patch.object(app.requests, "get", side_effect=supabase_get):
            ledger = self.client.get("/api/fees").get_json()
            parent = self.client.post(
                "/api/parent/login",
                json={"phone": family["guardian_phone"], "password": family["password"]},
            ).get_json()

        self.assertEqual(ledger["online_extra_fee"], 675)
        self.assertEqual(ledger["fees"][0]["online_fee"], 1875)
        self.assertEqual(parent["fee_info"]["online_surcharge"], 675)
        self.assertEqual(parent["fee_info"]["online_fee"], 1875)

    def test_individual_fee_status_rolls_up_to_family_balance(self):
        family = {
            "id": "family-1",
            "custom_monthly_fee": 1000,
            "students": [
                {"id": "student-1", "name": "One", "custom_monthly_fee": 400, "is_active": True},
                {"id": "student-2", "name": "Two", "custom_monthly_fee": 600, "is_active": True},
            ],
        }
        partial = app.summarize_family_fee(
            family,
            None,
            {"student-1": {"status": "PAID", "base_fee": 400, "payment_method": "CASH"}},
        )
        self.assertEqual(partial["billing_mode"], "STUDENT")
        self.assertEqual(partial["status"], "PARTIALLY_PAID")
        self.assertEqual(partial["amount_paid"], 400)
        self.assertEqual(partial["balance_due"], 600)

        family_paid = app.summarize_family_fee(
            family,
            {"id": "family-invoice", "status": "PAID", "payment_method": "JAZZCASH"},
            {},
        )
        self.assertEqual(family_paid["status"], "PAID")
        self.assertTrue(all(payment["covered_by_family"] for payment in family_paid["student_payments"]))

    def test_manual_fee_ticks_record_family_and_student_payments(self):
        family = {
            "id": "family-1",
            "custom_monthly_fee": 1000,
            "students": [
                {"id": "student-1", "name": "One", "custom_monthly_fee": 400, "is_active": True},
                {"id": "student-2", "name": "Two", "custom_monthly_fee": 600, "is_active": True},
            ],
        }

        def supabase_get(url, **kwargs):
            if "families" in url:
                return response([family])
            if "academy_settings" in url:
                return response([{"online_extra_fee": 175}])
            if "fee_invoices" in url:
                return response([])
            self.fail(f"Unexpected Supabase request: {url}")

        with patch.object(app.requests, "get", side_effect=supabase_get), patch.object(
            app.requests, "post", return_value=response([{"id": "paid-invoice"}])
        ) as post_request:
            family_result = self.client.post(
                "/api/fees/mark-paid",
                json={
                    "family_id": "family-1",
                    "is_paid": True,
                    "payment_method": "CASH",
                },
            )
        self.assertEqual(family_result.status_code, 200)
        family_invoice = post_request.call_args.kwargs["json"]
        self.assertEqual(family_invoice["base_fee"], 1000)
        self.assertEqual(family_invoice["online_surcharge"], 0)
        self.assertNotIn("student_id", family_invoice)

        def individual_supabase_get(url, **kwargs):
            if "families" in url:
                return response([family])
            if "academy_settings" in url:
                return response([{"online_extra_fee": 175}])
            if "fee_invoices" in url:
                return response([])
            self.fail(f"Unexpected Supabase request: {url}")

        with patch.object(app.requests, "get", side_effect=individual_supabase_get), patch.object(
            app.requests, "post", return_value=response([{"id": "student-invoice"}])
        ) as post_request:
            student_result = self.client.post(
                "/api/fees/mark-paid",
                json={
                    "family_id": "family-1",
                    "student_id": "student-1",
                    "is_paid": True,
                    "payment_method": "EASYPAISA",
                },
            )
        self.assertEqual(student_result.status_code, 200)
        student_invoice = post_request.call_args.kwargs["json"]
        self.assertEqual(student_invoice["student_id"], "student-1")
        self.assertEqual(student_invoice["base_fee"], 400)
        self.assertEqual(student_invoice["online_surcharge"], 175)
        self.assertEqual(student_invoice["payment_method"], "EASYPAISA")

    def test_individual_tick_is_blocked_when_fee_breakdown_is_incomplete(self):
        family = {
            "id": "family-1",
            "custom_monthly_fee": 1000,
            "students": [
                {"id": "student-1", "custom_monthly_fee": 400, "is_active": True},
                {"id": "student-2", "custom_monthly_fee": 0, "is_active": True},
            ],
        }
        with patch.object(app.requests, "get", side_effect=[
            response([family]),
            response([]),
        ]), patch.object(app.requests, "post") as post_request:
            result = self.client.post(
                "/api/fees/mark-paid",
                json={
                    "family_id": "family-1",
                    "student_id": "student-1",
                    "is_paid": True,
                    "payment_method": "CASH",
                },
            )
        self.assertEqual(result.status_code, 409)
        self.assertIn("individual fee", result.get_json()["error"])
        post_request.assert_not_called()

    def test_individual_payment_tick_requires_the_student_invoice_migration(self):
        family = {
            "id": "family-1",
            "custom_monthly_fee": 1000,
            "students": [
                {"id": "student-1", "custom_monthly_fee": 1000, "is_active": True},
            ],
        }

        def supabase_get(url, **kwargs):
            if "families" in url:
                return response([family])
            if "fee_invoices" in url and kwargs.get("params", {}).get("student_id"):
                return Mock(
                    ok=False,
                    status_code=400,
                    json=lambda: {"message": "column fee_invoices.student_id does not exist"},
                    text="column fee_invoices.student_id does not exist",
                )
            if "fee_invoices" in url:
                return response([])
            self.fail(f"Unexpected Supabase request: {url}")

        with patch.object(app.requests, "get", side_effect=supabase_get), patch.object(
            app.requests, "post"
        ) as post_request:
            result = self.client.post(
                "/api/fees/mark-paid",
                json={
                    "family_id": "family-1",
                    "student_id": "student-1",
                    "is_paid": True,
                    "payment_method": "CASH",
                },
            )

        self.assertEqual(result.status_code, 503)
        self.assertIn("migration.sql", result.get_json()["error"])
        post_request.assert_not_called()

    def test_parent_online_payment_requests_only_the_remaining_student_balance(self):
        family = {
            "id": "family-1",
            "custom_monthly_fee": 1000,
            "students": [
                {"id": "student-1", "custom_monthly_fee": 400, "is_active": True},
                {"id": "student-2", "custom_monthly_fee": 600, "is_active": True},
            ],
        }
        invoices = [
            {"student_id": "student-1", "status": "PAID", "payment_method": "CASH"},
            {"student_id": "student-2", "status": "PENDING"},
        ]

        def supabase_get(url, **kwargs):
            if "families" in url:
                return response([family])
            if "academy_settings" in url:
                return response([{"online_extra_fee": 175}])
            if "fee_invoices" in url and kwargs.get("params", {}).get("student_id") == "is.null":
                return response([])
            if "fee_invoices" in url:
                return response(invoices)
            self.fail(f"Unexpected Supabase request: {url}")

        with patch.object(app.requests, "get", side_effect=supabase_get), patch.object(
            app.requests, "post", return_value=response([{"id": "family-invoice"}])
        ) as post_request:
            result = self.client.post(
                "/api/parent/submit-payment",
                json={
                    "family_id": "family-1",
                    "payment_method": "JAZZCASH",
                    "transaction_ref": "test-reference",
                },
            )

        self.assertEqual(result.status_code, 200, result.get_json())
        saved_invoice = post_request.call_args.kwargs["json"]
        self.assertEqual(saved_invoice["base_fee"], 600)
        self.assertEqual(saved_invoice["online_surcharge"], 175)

    def test_parse_money_bounds_rounding_and_invalid_payment_inputs(self):
        self.assertEqual(app.parse_money("1.49"), 1)
        self.assertEqual(app.parse_money("1.50"), 2)
        self.assertEqual(app.parse_money("10000000"), 10_000_000)
        for invalid in (-1, float("nan"), float("inf"), 10_000_001, True, None, "not-money"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                app.parse_money(invalid)
        with self.assertRaises(ValueError):
            app.parse_money(0, allow_zero=False)

        invoice, error, status = app.save_fee_invoice(
            "family-1", "December 2026", None, {"base_fee": -20, "status": "PAID"}
        )
        self.assertIsNone(invoice)
        self.assertIn("negative", error.lower())
        self.assertEqual(status, 400)

        invalid_cash = self.client.post("/api/fees/receive-cash", json={"family_id": "family-1", "amount": "NaN"})
        invalid_online = self.client.post("/api/fees/approve-online", json={"family_id": "family-1", "amount": 10_000_001})
        self.assertEqual(invalid_cash.status_code, 400)
        self.assertEqual(invalid_online.status_code, 400)

    def test_fetch_all_reads_more_than_one_postgrest_page(self):
        first_page = [{"id": f"student-{index}"} for index in range(1000)]
        second_page = [{"id": f"student-{index}"} for index in range(1000, 1005)]

        def fake_get(url, headers=None, params=None):
            if headers["Range"] == "0-999":
                return response(first_page)
            if headers["Range"] == "1000-1999":
                return response(second_page)
            self.fail(f"Unexpected range: {headers.get('Range')}")

        with patch.object(app, "_sb_get", side_effect=fake_get) as get_request:
            rows, error = app.fetch_all("students", params={"select": "id", "is_active": "eq.true"})
        self.assertIsNone(error)
        self.assertEqual(len(rows), 1005)
        self.assertEqual(get_request.call_count, 2)

    def test_cash_payment_month_and_due_date_use_pkt_clock(self):
        pkt_time = app.datetime(2027, 1, 1, 5, 30, tzinfo=app.PKT_TZ)
        with patch.object(app, "pkt_now", return_value=pkt_time), \
               patch.object(app, "_family_fee_summary_for_month", return_value=({"status": "PENDING", "billing_mode": "FAMILY", "balance_due": 2}, None, None, None)), \
             patch.object(app, "save_fee_invoice", return_value=({"id": "invoice-1"}, None, None)) as save_invoice:
            result = self.client.post("/api/fees/receive-cash", json={
                "family_id": "family-1", "amount": "1.50",
            })
        self.assertEqual(result.status_code, 200)
        self.assertEqual(save_invoice.call_args.args[1], "January 2027")
        payload = save_invoice.call_args.args[3]
        self.assertEqual(payload["due_date"], "2027-01-01")
        self.assertEqual(payload["base_fee"], 2)

    def test_payment_request_id_replays_success_and_is_family_scoped(self):
        with patch.object(app, "_payment_request_cache", {}), \
               patch.object(app, "_family_fee_summary_for_month", return_value=({"status": "PENDING", "billing_mode": "FAMILY", "balance_due": 500}, None, None, None)), \
             patch.object(app, "save_fee_invoice", return_value=({"id": "invoice-1"}, None, None)) as save_invoice:
            first = self.client.post("/api/fees/receive-cash", json={
                "family_id": "family-1", "amount": 500, "request_id": "retry-001",
            })
            replay = self.client.post("/api/fees/receive-cash", json={
                "family_id": "family-1", "amount": 999, "request_id": "retry-001",
            })
            cross_family = self.client.post("/api/fees/receive-cash", json={
                "family_id": "family-2", "amount": 500, "request_id": "retry-001",
            })
        self.assertEqual(first.status_code, 200)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.get_json(), first.get_json())
        self.assertEqual(cross_family.status_code, 403)
        self.assertEqual(save_invoice.call_count, 1)

    def test_manual_cash_cannot_overpay_or_mark_a_partial_amount_paid(self):
        summary = {"status": "PENDING", "billing_mode": "FAMILY", "balance_due": 500}
        with patch.object(app, "_family_fee_summary_for_month", return_value=(summary, None, None, None)), \
             patch.object(app, "save_fee_invoice") as save_invoice:
            overpaid = self.client.post("/api/fees/receive-cash", json={"family_id": "family-1", "amount": 501})
            underpaid = self.client.post("/api/fees/receive-cash", json={"family_id": "family-1", "amount": 499})
        self.assertEqual(overpaid.status_code, 400)
        self.assertEqual(underpaid.status_code, 409)
        save_invoice.assert_not_called()

    def test_approving_same_online_transaction_twice_is_a_noop(self):
        pending = {"status": "PENDING", "billing_mode": "FAMILY", "balance_due": 500}
        paid = {"status": "PAID", "billing_mode": "FAMILY", "balance_due": 0}
        approved_invoice = {"id": "invoice-1", "transaction_ref": "TID-500", "status": "PAID"}
        with patch.object(app, "_family_fee_summary_for_month", side_effect=[
            (pending, None, None, None),
            (paid, approved_invoice, None, None),
        ]), patch.object(app, "save_fee_invoice", return_value=(approved_invoice, None, None)) as save_invoice:
            first = self.client.post("/api/fees/approve-online", json={
                "family_id": "family-1", "amount": 500, "online_surcharge": 200,
                "payment_method": "JAZZCASH", "transaction_ref": "TID-500",
            })
            second = self.client.post("/api/fees/approve-online", json={
                "family_id": "family-1", "amount": 500, "online_surcharge": 200,
                "payment_method": "JAZZCASH", "transaction_ref": "TID-500",
            })
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.get_json()["already_approved"])
        self.assertEqual(save_invoice.call_count, 1)

    def test_concurrent_invoice_saves_create_one_row(self):
        saved_rows = []

        def fake_get(url, **kwargs):
            return response(list(saved_rows))

        def fake_post(url, **kwargs):
            row = {"id": "invoice-1", **kwargs["json"]}
            saved_rows.append(row)
            return response([row])

        with patch.object(app.requests, "get", side_effect=fake_get), \
             patch.object(app.requests, "post", side_effect=fake_post), \
             patch.object(app.requests, "patch", side_effect=lambda url, **kwargs: response([saved_rows[0]])):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: app.save_fee_invoice(
                    "family-1", "December 2026", None,
                    {"base_fee": 500, "online_surcharge": 0, "status": "PAID"},
                    allow_create=True,
                ), range(2)))
        self.assertEqual(len(saved_rows), 1)
        self.assertTrue(all(error is None for _, error, _ in results))

    def test_duplicate_parent_transaction_reference_is_rejected(self):
        current_month = app.pkt_now().strftime("%B %Y")
        family = {
            "id": "family-1",
            "guardian_name": "Test Family",
            "guardian_phone": "03001112233",
            "custom_monthly_fee": 1000,
            "students": [],
        }
        pending_invoice = {
            "id": "invoice-1",
            "family_id": "family-1",
            "month_year": current_month,
            "status": "VERIFICATION_PENDING",
            "base_fee": 1000,
            "online_surcharge": 200,
            "transaction_ref": "TID-123",
        }

        def fake_get(url, **kwargs):
            if "families" in url:
                return response([family])
            if "academy_settings" in url:
                return response([{"online_extra_fee": 200}])
            if "fee_invoices" in url:
                return response([pending_invoice])
            self.fail(f"Unexpected request: {url}")

        with patch.object(app.requests, "get", side_effect=fake_get), \
             patch.object(app, "save_fee_invoice") as save_invoice:
            result = self.client.post("/api/parent/submit-payment", json={
                "family_id": "family-1",
                "transaction_ref": "tid-123",
                "payment_method": "JAZZCASH",
            })
        self.assertEqual(result.status_code, 409)
        self.assertIn("already submitted", result.get_json()["error"])
        save_invoice.assert_not_called()

    def test_family_phone_conflict_is_clear_and_prevents_update(self):
        with patch.object(app.requests, "get", return_value=response([
            {"id": "other-family", "guardian_phone": "+92 300 1234567"},
        ])) as get_request:
            result = self.client.patch(
                "/api/families/current-family",
                json={"guardian_phone": "03001234567"},
            )
        self.assertEqual(result.status_code, 409)
        self.assertIn("already used", result.get_json()["error"])
        get_request.assert_called_once()

    def test_family_password_update_synchronizes_linked_students(self):
        with patch.object(app.requests, "get", return_value=response([
            {"id": "family-1", "guardian_phone": "03000000000"},
        ])), patch.object(app.requests, "patch", return_value=response([])) as patch_request:
            result = self.client.patch(
                "/api/families/family-1",
                json={"guardian_phone": "03000000000", "password": "654321"},
            )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(patch_request.call_count, 2)
        self.assertEqual(patch_request.call_args_list[1].kwargs["json"], {"password": "654321"})

    def test_student_edit_accepts_all_requested_fields_and_rejects_old_class_labels(self):
        invalid = self.client.patch(
            "/api/students/student-1",
            json={"class_level": "Grade 7"},
        )
        self.assertEqual(invalid.status_code, 400)

        with patch.object(app.requests, "patch", return_value=response([])) as patch_request:
            result = self.client.patch(
                "/api/students/student-1",
                json={
                    "name": "Student",
                    "class_level": "Class 7",
                    "school_name": "School",
                    "hall_name": "Hall 2",
                    "subjects_mode": "SPECIFIC",
                    "selected_subjects": ["Math"],
                    "custom_monthly_fee": 500,
                    "is_active": False,
                },
            )
        self.assertEqual(result.status_code, 200)
        self.assertFalse(patch_request.call_args.kwargs["json"]["is_active"])
        self.assertEqual(patch_request.call_args.kwargs["json"]["selected_subjects"], ["Math"])

    def test_halls_management_and_bulk_assignment(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            temp_halls_file = str(Path(tmp_dir) / "halls.json")
            with patch.object(app, "HALLS_FILE", temp_halls_file):
                with patch.object(app.requests, "get", return_value=response([])):
                    initial = self.client.get("/api/halls")
                self.assertEqual(initial.status_code, 200)
                self.assertEqual(initial.get_json()["halls"], ["Hall 1", "Hall 2"])

                added = self.client.post("/api/halls", json={"name": "Girls Hall"})
                self.assertEqual(added.status_code, 201)
                self.assertIn("Girls Hall", added.get_json()["halls"])

                duplicate = self.client.post("/api/halls", json={"name": "girls hall"})
                self.assertEqual(duplicate.status_code, 409)

                with patch.object(app.requests, "patch", return_value=response([])) as patch_req:
                    renamed = self.client.patch(
                        "/api/halls",
                        json={"old_name": "Girls Hall", "new_name": "Senior Hall"},
                    )
                self.assertEqual(renamed.status_code, 200)
                self.assertIn("Senior Hall", renamed.get_json()["halls"])
                self.assertNotIn("Girls Hall", renamed.get_json()["halls"])
                self.assertEqual(patch_req.call_args.kwargs["json"], {"hall_name": "Senior Hall"})

                with patch.object(app.requests, "patch", return_value=response([])) as assign_req:
                    assigned = self.client.post(
                        "/api/halls/assign",
                        json={"student_ids": ["s1", "s2"], "hall_name": "Senior Hall"},
                    )
                self.assertEqual(assigned.status_code, 200)
                self.assertEqual(assigned.get_json()["updated"], 2)
                self.assertEqual(assign_req.call_args.kwargs["params"], {"id": "in.(s1,s2)"})

                with patch.object(app.requests, "patch", return_value=response([])) as del_req:
                    deleted = self.client.delete(
                        "/api/halls",
                        json={"name": "Senior Hall", "reassign_to": "Hall 1"},
                    )
                self.assertEqual(deleted.status_code, 200)
                self.assertEqual(deleted.get_json()["halls"], ["Hall 1", "Hall 2"])
                self.assertEqual(del_req.call_args.kwargs["json"], {"hall_name": "Hall 1"})

    def test_attendance_history_groups_separately_by_class_and_includes_custom_sundays(self):
        bad = self.client.get("/api/attendance/history?start_date=2026-11-30&end_date=2026-11-01")
        self.assertEqual(bad.status_code, 400)

        students_data = [
            {"id": "s1", "name": "Ali", "class_level": "Class 9", "hall_name": "Hall 1", "families": {"guardian_name": "Khan"}},
            {"id": "s2", "name": "Sara", "class_level": "Class 10", "hall_name": "Hall 2", "families": {"guardian_name": "Malik"}},
        ]
        attendance_data = [
            {"attendance_date": "2026-11-28", "student_id": "s1", "status": "PRESENT", "marked_by": "Admin"},
            {"attendance_date": "2026-11-29", "student_id": "s1", "status": "ABSENT", "marked_by": "Admin"},
            {"attendance_date": "2026-11-29", "student_id": "s2", "status": "PRESENT", "marked_by": "Admin"},
        ]
        sunday_data = [
            {"id": "2026-11-29", "date": "2026-11-29", "classes": ["Class 9", "Class 10"], "note": "Mock test"},
        ]

        def fake_get(url, headers=None, params=None):
            if url.split("?", 1)[0].endswith("/students"):
                return response(students_data)
            if url.split("?", 1)[0].endswith("/attendance"):
                return response(attendance_data)
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(app.requests, "get", side_effect=fake_get), \
             patch.object(app, "load_sunday_schedule", return_value=sunday_data):
            res = self.client.get("/api/attendance/history?start_date=2026-11-25&end_date=2026-11-30")

        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["totals"]["total_classes"], 2)
        self.assertEqual(body["totals"]["custom_sundays_count"], 1)

        cls9, cls10 = body["classes"][0], body["classes"][1]
        self.assertEqual(cls9["class_level"], "Class 9")
        self.assertEqual(cls10["class_level"], "Class 10")
        self.assertEqual([d["date"] for d in cls9["dates"]], ["2026-11-28", "2026-11-29"])
        self.assertTrue(cls9["dates"][1]["is_custom_sunday"])
        self.assertEqual(cls9["students"][0]["present_days"], 1)
        self.assertEqual(cls9["students"][0]["absent_days"], 1)
        self.assertEqual(cls9["students"][0]["sunday_absent"], 1)
        self.assertEqual(cls10["students"][0]["sunday_present"], 1)

    def test_attendance_history_uses_only_published_statuses(self):
        students_data = [
            {"id": "s1", "name": "Ali", "class_level": "Class 1", "hall_name": "Hall 1", "families": {}},
        ]
        attendance_data = [
            {"attendance_date": "2026-11-24", "student_id": "s1", "status": "ABSENT", "marked_by": "[DRAFT] Teacher"},
            {"attendance_date": "2026-11-25", "student_id": "s1", "status": "ABSENT", "marked_by": "[DRAFT:PRESENT] Teacher"},
            {"attendance_date": "2026-11-26", "student_id": "s1", "status": "ABSENT", "marked_by": "Teacher"},
        ]

        def fake_get(url, headers=None, params=None):
            if url.split("?", 1)[0].endswith("/students"):
                return response(students_data)
            if url.split("?", 1)[0].endswith("/attendance"):
                return response(attendance_data)
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(app.requests, "get", side_effect=fake_get), \
             patch.object(app, "load_sunday_schedule", return_value=[]):
            result = self.client.get("/api/attendance/history?start_date=2026-11-24&end_date=2026-11-26")

        self.assertEqual(result.status_code, 200)
        student = result.get_json()["classes"][0]["students"][0]
        self.assertEqual(student["records"], {"2026-11-25": "PRESENT", "2026-11-26": "ABSENT"})
        self.assertEqual(student["present_days"], 1)
        self.assertEqual(student["absent_days"], 1)

    def test_staff_auth_protects_admin_and_teacher_routes_and_keeps_parent_public(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with patch.object(app, "ADMIN_PASSWORD", "ADM-PASS1"), \
                 patch.object(app, "TEACHER_ACCOUNTS", {"Amina": "AMN-1111", "Khadija": "KHD-2222"}):
                # Unauthenticated Admin & Teacher redirect to /login; APIs return 401
                self.assertEqual(self.client.get("/").status_code, 302)
                self.assertEqual(self.client.get("/teacher").status_code, 302)
                self.assertEqual(self.client.get("/api/families").status_code, 401)
                self.assertEqual(
                    self.client.get("/api/attendance/history?start_date=2026-11-24&end_date=2026-11-26").status_code,
                    401,
                )
                # Parent portal remains public
                self.assertEqual(self.client.get("/parent").status_code, 200)

                # Amina cannot log in with Khadija's password
                bad = self.client.post("/login", data={"role": "teacher", "teacher_name": "Amina", "password": "KHD-2222"})
                self.assertEqual(bad.status_code, 401)

                # Amina logs in with her own password -> sees /teacher (all halls) and cannot access Admin /api/families
                res = self.client.post("/login", data={"role": "teacher", "teacher_name": "Amina", "password": "AMN-1111"})
                self.assertEqual(res.status_code, 302)
                teacher_page = self.client.get("/teacher")
                self.assertEqual(teacher_page.status_code, 200)
                self.assertIn(b"Amina", teacher_page.data)
                self.assertIn(b"Attendance History", teacher_page.data)
                self.assertEqual(self.client.get("/api/families").status_code, 401)
                with patch.object(app.requests, "get", side_effect=[response([]), response([])]):
                    teacher_history = self.client.get(
                        "/api/attendance/history?start_date=2026-11-24&end_date=2026-11-26"
                    )
                self.assertEqual(teacher_history.status_code, 200)
                self.assertEqual(self.client.get("/teacher").status_code, 200)

                # Attendance marked by Amina is stamped as Amina regardless of client body
                with patch.object(app.requests, "post", return_value=response([])) as post_req:
                    mark = self.client.post(
                        "/api/attendance?date=2026-11-30",
                        json={"records": [{"student_id": "s1", "status": "PRESENT"}], "marked_by": "SomeoneElse"},
                    )
                self.assertEqual(mark.status_code, 200)
                self.assertEqual(post_req.call_args.kwargs["json"][0]["marked_by"], "Amina")

                # Admin login allows / and Admin APIs
                res = self.client.post("/login", data={"role": "admin", "password": "ADM-PASS1"})
                self.assertEqual(res.status_code, 302)
                self.assertEqual(self.client.get("/").status_code, 200)

                # Logout clears session
                self.client.get("/logout")
                self.assertEqual(self.client.get("/").status_code, 302)
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_generated_password_is_strong_readable_code(self):
        pw = app.generate_password()
        self.assertRegex(pw, r"^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$")

    def test_quiz_edit_delete_and_score_upsert_and_clear(self):
        with patch.object(app.requests, "patch", return_value=response([{"id": "q1", "title": "Updated Quiz"}])) as patch_req:
            edited = self.client.patch(
                "/api/quizzes/q1",
                json={"title": "Updated Quiz", "class_level": "Pre-9th", "total_marks": 25},
            )
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(patch_req.call_args.kwargs["json"]["class_level"], "Pre-9th")

        with patch.object(app.requests, "post", return_value=response([])) as post_req:
            saved = self.client.post(
                "/api/quizzes/q1/scores",
                json={"scores": [{"student_id": "s1", "marks_obtained": 22, "teacher_remark": "Great"}]},
            )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(post_req.call_args.kwargs["params"], {"on_conflict": "quiz_id,student_id"})

        with patch.object(app.requests, "delete", return_value=response([])) as del_score:
            cleared = self.client.delete("/api/quizzes/q1/scores/s1")
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(del_score.call_args.kwargs["params"], {"quiz_id": "eq.q1", "student_id": "eq.s1"})

        with patch.object(app.requests, "delete", return_value=response([])) as del_quiz:
            removed = self.client.delete("/api/quizzes/q1")
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(del_quiz.call_args.kwargs["params"], {"id": "eq.q1"})

    def test_teacher_class_scope_uses_halls_when_classes_are_unassigned(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with self.client.session_transaction() as sess:
                sess["role"] = "teacher"
                sess["teacher_id"] = "teacher-1"
            with patch.object(app, "_get_active_kv_teacher", return_value={"classes": [], "halls": ["Hall A"]}), \
                 patch.object(app, "_get_allowed_teacher_halls", return_value={"Hall A"}), \
                 patch.object(app, "load_classes", return_value=["Class 2", "Class 3"]), \
                 patch.object(app.requests, "get", return_value=response([
                     {"class_level": "Class 2", "hall_name": "Hall A"},
                     {"class_level": "Class 3", "hall_name": "Hall B"},
                 ])):
                classes = self.client.get("/api/classes")
                self.assertEqual(classes.status_code, 200)
                self.assertEqual(classes.get_json()["classes"], ["Class 2"])

                with patch.object(app.requests, "post", return_value=response([{"id": "quiz-2"}])) as post_request:
                    created = self.client.post("/api/quizzes", json={
                        "class_level": "Class 2",
                        "title": "Hall A Quiz",
                        "subject": "Math",
                        "total_marks": 20,
                    })
                self.assertEqual(created.status_code, 201)
                self.assertEqual(post_request.call_count, 1)

            with app.app.test_request_context("/"):
                app.session["role"] = "admin"
                self.assertIsNone(app.teacher_quiz_class_scope())
                self.assertTrue(app.teacher_can_manage_quiz_class("Class 3"))
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_teacher_quiz_create_edit_delete_and_marks_enforce_assigned_class(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with self.client.session_transaction() as sess:
                sess["role"] = "teacher"
                sess["teacher_name"] = "Class 2 Teacher"

            with patch.object(app, "teacher_quiz_class_scope", return_value={"Class 2"}), \
                 patch.object(app.requests, "post") as post_request:
                denied_create = self.client.post("/api/quizzes", json={
                    "class_level": "Class 3", "title": "Quiz", "subject": "Math", "total_marks": 20,
                })
            self.assertEqual(denied_create.status_code, 403)
            post_request.assert_not_called()

            with patch.object(app, "teacher_quiz_class_scope", return_value={"Class 2"}), \
                 patch.object(app.requests, "post", return_value=response([{"id": "q2"}])) as post_request:
                allowed_create = self.client.post("/api/quizzes", json={
                    "class_level": "Class 2", "title": "Quiz", "subject": "Math", "total_marks": 20,
                })
            self.assertEqual(allowed_create.status_code, 201)
            self.assertEqual(post_request.call_count, 1)

            with patch.object(app, "teacher_quiz_class_scope", return_value={"Class 2"}), \
                 patch.object(app.requests, "get", return_value=response([{"id": "q3", "class_level": "Class 3"}])), \
                 patch.object(app.requests, "patch") as patch_request:
                denied_edit = self.client.patch("/api/quizzes/q3", json={"title": "Changed"})
            self.assertEqual(denied_edit.status_code, 403)
            patch_request.assert_not_called()

            with patch.object(app, "teacher_quiz_class_scope", return_value={"Class 2"}), \
                 patch.object(app.requests, "get", return_value=response([{"id": "q3", "class_level": "Class 3"}])), \
                 patch.object(app.requests, "delete") as delete_request:
                denied_delete = self.client.delete("/api/quizzes/q3")
            self.assertEqual(denied_delete.status_code, 403)
            delete_request.assert_not_called()

            with patch.object(app, "teacher_quiz_class_scope", return_value={"Class 2"}), \
                 patch.object(app, "_get_allowed_teacher_halls", return_value={"Hall A"}), \
                 patch.object(app.requests, "get", side_effect=[
                     response([{"id": "q2", "class_level": "Class 2"}]),
                     response([{"id": "student-1", "class_level": "Class 2", "hall_name": "Hall A"}]),
                 ]), \
                 patch.object(app.requests, "post", return_value=response([])) as post_request:
                allowed_marks = self.client.post("/api/quizzes/q2/scores", json={
                    "scores": [{"student_id": "student-1", "marks_obtained": 10}],
                })
            self.assertEqual(allowed_marks.status_code, 200)
            self.assertEqual(post_request.call_count, 1)
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_teacher_cannot_enter_marks_for_student_outside_assigned_halls(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with self.client.session_transaction() as sess:
                sess["role"] = "teacher"
                sess["teacher_name"] = "Class 2 Teacher"
            with patch.object(app, "teacher_quiz_class_scope", return_value={"Class 2"}), \
                 patch.object(app, "_get_allowed_teacher_halls", return_value={"Hall A"}), \
                 patch.object(app.requests, "get", side_effect=[
                     response([{"id": "q2", "class_level": "Class 2"}]),
                     response([{"id": "student-1", "class_level": "Class 2", "hall_name": "Hall B"}]),
                 ]), \
                 patch.object(app.requests, "post") as post_request:
                denied = self.client.post("/api/quizzes/q2/scores", json={
                    "scores": [{"student_id": "student-1", "marks_obtained": 10}],
                })
            self.assertEqual(denied.status_code, 403)
            post_request.assert_not_called()
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_push_subscription_and_fee_reminder_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            temp_subs = str(Path(tmp_dir) / "push_subscriptions.json")
            with patch.object(app, "PUSH_SUBS_FILE", temp_subs), \
                 patch.object(app, "VAPID_PUBLIC_KEY", "pub-test"), \
                 patch.object(app, "VAPID_PRIVATE_KEY", "priv-test"):
                key_res = self.client.get("/api/parent/push/public-key")
                self.assertEqual(key_res.status_code, 200)
                self.assertTrue(key_res.get_json()["enabled"])

                sub_res = self.client.post(
                    "/api/parent/push/subscribe",
                    json={
                        "family_id": "fam-1",
                        "subscription": {"endpoint": "https://push.example/123", "keys": dict(VALID_PUSH_KEYS)},
                    },
                )
                self.assertEqual(sub_res.status_code, 201)

                def fake_get(url, headers=None, params=None):
                    if url.endswith("/families"):
                        return response([{"id": "fam-1", "guardian_name": "Ali", "custom_monthly_fee": 5000, "custom_due_day": 10}])
                    if url.endswith("/fee_invoices"):
                        return response([])
                    raise AssertionError(f"Unexpected URL: {url}")

                with patch.object(app.requests, "get", side_effect=fake_get), \
                     patch.object(app, "webpush") as mock_push:
                    rem = self.client.post("/api/fees/send-reminder", json={"send_all": True})
                self.assertEqual(rem.status_code, 200)
                self.assertEqual(rem.get_json()["sent"], 1)
                self.assertEqual(mock_push.call_count, 1)

    def test_auto_due_date_reminders_send_once_daily_from_due_day_until_paid(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            temp_subs = str(Path(tmp_dir) / "push_subscriptions.json")
            temp_log = str(Path(tmp_dir) / "fee_reminder_log.json")
            fams = [
                {"id": "fam-due15", "guardian_name": "Mahnoor Family", "custom_monthly_fee": 4500, "custom_due_day": 15},
            ]
            invoices_state = {"rows": []}

            def fake_get(url, headers=None, params=None, timeout=None):
                if url.endswith("/families"):
                    return response(fams)
                if url.endswith("/fee_invoices"):
                    return response(invoices_state["rows"])
                raise AssertionError(f"Unexpected URL: {url}")

            with patch.object(app, "PUSH_SUBS_FILE", temp_subs), \
                 patch.object(app, "FEE_REMINDER_LOG_FILE", temp_log), \
                 patch.object(app, "VAPID_PUBLIC_KEY", "pub-test"), \
                 patch.object(app, "VAPID_PRIVATE_KEY", "priv-test"), \
                 patch.object(app, "SUPABASE_URL", "https://example.supabase.co"), \
                 patch.object(app, "SUPABASE_KEY", "test-key"), \
                 patch.object(app.requests, "get", side_effect=fake_get), \
                 patch.object(app, "webpush") as mock_push:
                app.save_push_subscriptions([{"family_id": "fam-due15", "subscription": {"endpoint": "https://push.example/1"}}])

                # Dec 9 (6 days before 15th): should NOT send
                r1 = app.run_due_date_auto_reminders(today=app.date(2026, 12, 9))
                self.assertEqual(r1["sent"], 0)

                # Dec 10 (5 days before 15th): sends first reminder
                r2 = app.run_due_date_auto_reminders(today=app.date(2026, 12, 10))
                self.assertEqual(r2["sent"], 1)

                # Dec 10 again same day: skipped
                r3 = app.run_due_date_auto_reminders(today=app.date(2026, 12, 10))
                self.assertEqual(r3["sent"], 0)
                self.assertEqual(r3["skipped_already_sent"], 1)

                # Dec 11 (next day — 1 day skip): skipped!
                r4 = app.run_due_date_auto_reminders(today=app.date(2026, 12, 11))
                self.assertEqual(r4["sent"], 0)
                self.assertEqual(r4["skipped_already_sent"], 1)

                # Dec 12 (alternate day, still unpaid): sends again
                r5 = app.run_due_date_auto_reminders(today=app.date(2026, 12, 12))
                self.assertEqual(r5["sent"], 1)

                # Mark PAID -> Dec 14: stops sending
                invoices_state["rows"] = [{"family_id": "fam-due15", "status": "PAID"}]
                r6 = app.run_due_date_auto_reminders(today=app.date(2026, 12, 14))
                self.assertEqual(r6["sent"], 0)
                self.assertEqual(mock_push.call_count, 2)

    def test_auto_due_date_reminders_handle_unsubscribed_and_student_fee_fallback(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            temp_subs = str(Path(tmp_dir) / "push_subscriptions.json")
            temp_log = str(Path(tmp_dir) / "fee_reminder_log.json")
            temp_hist = str(Path(tmp_dir) / "notifications_history.json")
            fams = [
                {
                    "id": "fam-nosub",
                    "guardian_name": "Unsubscribed Parent",
                    "custom_monthly_fee": 0,
                    "custom_due_day": 15,
                    "students": [{"id": "s1", "custom_monthly_fee": 3500, "is_active": True}],
                },
            ]

            def fake_get(url, headers=None, params=None, timeout=None):
                if url.endswith("/families"):
                    return response(fams)
                if url.endswith("/fee_invoices"):
                    return response([])
                raise AssertionError(f"Unexpected URL: {url}")

            with patch.object(app, "PUSH_SUBS_FILE", temp_subs), \
                 patch.object(app, "FEE_REMINDER_LOG_FILE", temp_log), \
                 patch.object(app, "NOTIF_HISTORY_FILE", temp_hist), \
                 patch.object(app, "VAPID_PUBLIC_KEY", "pub-test"), \
                 patch.object(app, "VAPID_PRIVATE_KEY", "priv-test"), \
                 patch.object(app, "SUPABASE_URL", "https://example.supabase.co"), \
                 patch.object(app, "SUPABASE_KEY", "test-key"), \
                 patch.object(app.requests, "get", side_effect=fake_get), \
                 patch.object(app, "webpush"):
                app.save_push_subscriptions([])

                # Dec 10 (5 days before 15th): records in-app reminder once and logs it
                r1 = app.run_due_date_auto_reminders(today=app.date(2026, 12, 10))
                self.assertEqual(r1["checked"], 1)
                self.assertEqual(r1["in_app_only"], 1)
                self.assertEqual(len(app.load_notif_history()), 1)
                self.assertIn("3,500", app.load_notif_history()[0]["body"])

                # Same day repeat (e.g. /health ping 30m later): skipped, does NOT duplicate history
                r2 = app.run_due_date_auto_reminders(today=app.date(2026, 12, 10))
                self.assertEqual(r2["skipped_already_sent"], 1)
                self.assertEqual(r2["in_app_only"], 0)
                self.assertEqual(len(app.load_notif_history()), 1)

    def test_parent_dashboard_filters_announcements_by_family_classes(self):
        family = {
            "id": "family-1",
            "guardian_phone": "03000000000",
            "guardian_name": "Nursery Parent",
            "password": "654321",
            "custom_monthly_fee": 1000,
            "custom_due_day": 10,
            "students": [{"id": "s1", "name": "Kid", "class_level": "Nursery", "is_active": True}],
        }
        announcements = [
            {"id": "a1", "title": "Class 10 Mock", "message": "Only 10th", "target_class": "Class 10"},
            {"id": "a2", "title": "Rain Holiday", "message": "All closed", "target_class": "ALL"},
            {"id": "a3", "title": "Nursery Craft", "message": "Bring colors", "target_class": "Nursery, Prep"},
        ]

        def supabase_get(url, **kwargs):
            if "/families?" in url:
                return response([family])
            if "academy_settings" in url:
                return response([{"online_extra_fee": 200}])
            if "announcements" in url:
                return response(announcements)
            return response([])

        with patch.object(app.requests, "get", side_effect=supabase_get):
            res = self.client.post("/api/parent/login", json={"phone": "03000000000", "password": "654321"})
        self.assertEqual(res.status_code, 200)
        titles = [a["title"] for a in res.get_json()["announcements"]]
        self.assertEqual(titles, ["Rain Holiday", "Nursery Craft"])

    def test_parent_notifications_deduplicates_absent_and_tags_quiz_kind(self):
        # Verify quiz push tags are saved as kind="quiz" (not "fee")
        with patch.object(app, "VAPID_PUBLIC_KEY", "pub"), patch.object(app, "VAPID_PRIVATE_KEY", "priv"):
            app.send_push_to_family(
                "fam-1",
                "PEMS Academy — Test Result (Ali)",
                "Ali scored 18/20 in Math Quiz.",
                tag="quiz-q1-s1",
                preloaded_subs=[],
            )
            app.send_push_to_family(
                "fam-1",
                "PEMS Academy — Ali Absent",
                "Assalam-o-Alaikum, Ali (Class 5) was marked Absent today (2026-12-06).",
                tag="absent-s1-2026-12-06",
                preloaded_subs=[],
            )

        def supabase_get(url, **kwargs):
            if url.endswith("/students"):
                return response([{"id": "s1", "name": "Ali", "class_level": "Class 5"}])
            if "announcements" in url:
                return response([])
            if url.endswith("/attendance"):
                return response([{"id": "att-1", "student_id": "s1", "attendance_date": "2026-12-06", "status": "ABSENT"}])
            return response([])

        with patch.object(app.requests, "get", side_effect=supabase_get):
            res = self.client.get("/api/parent/notifications?family_id=fam-1")
        self.assertEqual(res.status_code, 200)
        notifs = res.get_json()["notifications"]
        kinds = [n["kind"] for n in notifs]
        self.assertIn("quiz", kinds)
        self.assertEqual(kinds.count("absent"), 1)

    def test_parent_push_unsubscribe_and_test_self_enforce_family_ownership(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with patch.object(app, "VAPID_PUBLIC_KEY", "pub"), patch.object(app, "VAPID_PRIVATE_KEY", "priv"):
                app.save_push_subscriptions([
                    {"family_id": "fam-A", "subscription": {"endpoint": "https://push.example/fam-a"}},
                    {"family_id": "fam-B", "subscription": {"endpoint": "https://push.example/fam-b"}},
                ])
                with self.client.session_transaction() as sess:
                    sess["parent_family_id"] = "fam-A"

                # fam-A cannot unsubscribe fam-B's endpoint
                res_unsub = self.client.post("/api/parent/push/unsubscribe", json={"endpoint": "https://push.example/fam-b"})
                self.assertEqual(res_unsub.status_code, 403)
                self.assertEqual(len(app.load_push_subscriptions()), 2)

                # fam-A cannot relay test-self push to an unregistered / other family's endpoint
                res_ssrf = self.client.post(
                    "/api/parent/push/test-self",
                    json={"subscription": {"endpoint": "https://push.example/fam-b", "keys": dict(VALID_PUSH_KEYS)}},
                )
                self.assertEqual(res_ssrf.status_code, 403)

                # Even an old Parent Portal tab cannot send itself a diagnostic alert.
                with patch.object(app, "webpush") as mock_push:
                    res_ok = self.client.post(
                        "/api/parent/push/test-self",
                        json={"subscription": {"endpoint": "https://push.example/fam-a", "keys": dict(VALID_PUSH_KEYS)}},
                    )
                self.assertEqual(res_ok.status_code, 410)
                mock_push.assert_not_called()
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_teacher_push_unsubscribe_and_test_self_enforce_teacher_ownership(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with tempfile.TemporaryDirectory() as directory:
                with patch.object(app, "TEACHER_PUSH_SUBS_FILE", str(Path(directory) / "teacher-push.json")), \
                     patch.object(app, "VAPID_PUBLIC_KEY", "pub"), \
                     patch.object(app, "VAPID_PRIVATE_KEY", "priv"), \
                     patch.object(app, "_get_active_kv_teacher", return_value={"id": "teacher-a", "name": "Teacher A", "halls": ["ALL"]}):
                    sub_a = {"endpoint": "https://push.example/teacher-a", "keys": dict(VALID_PUSH_KEYS)}
                    sub_b = {"endpoint": "https://push.example/teacher-b", "keys": dict(VALID_PUSH_KEYS)}
                    app.save_teacher_push_subscriptions([
                        {"teacher_id": "teacher-a", "teacher_name": "Teacher A", "subscription": sub_a},
                        {"teacher_id": "teacher-b", "teacher_name": "Teacher B", "subscription": sub_b},
                    ])
                    with self.client.session_transaction() as sess:
                        sess["role"] = "teacher"
                        sess["teacher_id"] = "teacher-a"
                        sess["teacher_name"] = "Teacher A"

                    status = self.client.post("/api/teacher/push/status", json={"endpoint": sub_b["endpoint"]})
                    denied_unsubscribe = self.client.post("/api/teacher/push/unsubscribe", json={"endpoint": sub_b["endpoint"]})
                    denied_test = self.client.post("/api/parent/push/test-self", json={"subscription": sub_b})
                    self.assertEqual(status.status_code, 200)
                    self.assertFalse(status.get_json()["subscribed"])
                    self.assertEqual(denied_unsubscribe.status_code, 403)
                    self.assertEqual(denied_test.status_code, 403)
                    self.assertEqual(len(app.load_teacher_push_subscriptions()), 2)

                    with patch.object(app, "webpush") as push:
                        old_parent_tab = self.client.post("/api/parent/push/test-self",
                                                          json={"subscription": sub_a, "url": "/parent"})
                        self.assertEqual(old_parent_tab.status_code, 410)
                        push.assert_not_called()
                        teacher_test = self.client.post("/api/parent/push/test-self",
                                                        json={"subscription": sub_a, "url": "/teacher"})
                        self.assertEqual(teacher_test.status_code, 200)
                        push.assert_called_once()

                    allowed_unsubscribe = self.client.post("/api/teacher/push/unsubscribe", json={"endpoint": sub_a["endpoint"]})
                    self.assertEqual(allowed_unsubscribe.status_code, 200)
                    self.assertEqual(len(app.load_teacher_push_subscriptions()), 1)
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_push_dispatch_returns_results_for_every_subscription(self):
        subscriptions = [
            {"family_id": "family-1", "subscription": {"endpoint": f"https://push.example/{idx}"}}
            for idx in range(7)
        ]
        outcomes = [
            ("sent", item["subscription"]["endpoint"], None) if idx < 2 else
            ("failed", item["subscription"]["endpoint"], "provider error")
            for idx, item in enumerate(subscriptions)
        ]
        with patch.object(app, "VAPID_PUBLIC_KEY", "pub"), \
             patch.object(app, "VAPID_PRIVATE_KEY", "priv"), \
             patch.object(app, "_deliver_single_push", side_effect=outcomes):
            result = app.send_push_to_family(
                "family-1", "Title", "Body", preloaded_subs=subscriptions,
            )
        self.assertEqual(result["sent"], 2)
        self.assertEqual(result["failed"], 5)
        self.assertEqual(len(result["results"]), 7)
        self.assertEqual(sum(item["status"] == "failed" for item in result["results"]), 5)

    def test_push_subscribe_returns_502_when_persistence_fails(self):
        with patch.object(app, "upsert_push_subscription", return_value=False):
            res = self.client.post(
                "/api/parent/push/subscribe",
                json={
                    "family_id": "fam-1",
                    "subscription": {"endpoint": "https://push.example/fail", "keys": dict(VALID_PUSH_KEYS)},
                },
            )
        self.assertEqual(res.status_code, 502)
        self.assertIn("Could not save", res.get_json()["error"])

    def test_html_routes_set_private_no_cache_and_parent_session_works(self):
        page = self.client.get("/parent")
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-cache", page.headers.get("Cache-Control", ""))
        self.assertIn("Content-Security-Policy-Report-Only", page.headers)
        self.assertIn("https://cdn.tailwindcss.com", page.headers["Content-Security-Policy-Report-Only"])
        self.assertIn("connect-src", page.headers["Content-Security-Policy-Report-Only"])
        self.assertEqual(page.headers.get("X-Pems-Offline-Shell"), "public")
        teacher_page = self.client.get("/teacher")
        self.assertIsNone(teacher_page.headers.get("X-Pems-Offline-Shell"))
        versioned_static = self.client.get(f"/static/pems-theme.css?v={app.STATIC_ASSET_VERSION}")
        self.assertEqual(versioned_static.headers.get("Cache-Control"), "public, max-age=31536000, immutable")
        unversioned_static = self.client.get("/static/pems-theme.css")
        self.assertEqual(unversioned_static.headers.get("Cache-Control"), "public, max-age=86400")
        api_response = self.client.get("/api/parent/push/public-key")
        self.assertEqual(api_response.headers.get("Cache-Control"), "private, no-store")

        family = {
            "id": "fam-session-1",
            "guardian_phone": "03001112222",
            "guardian_name": "Session Parent",
            "password": "ABCD-1234",
            "custom_monthly_fee": 2000,
            "custom_due_day": 10,
            "students": [{"id": "s1", "name": "Kid", "class_level": "Class 5", "is_active": True}],
        }

        def supabase_get(url, **kwargs):
            if "families" in url:
                return response([family])
            if "academy_settings" in url:
                return response([{"online_extra_fee": 200}])
            return response([])

        with patch.object(app.requests, "get", side_effect=supabase_get):
            login_res = self.client.post("/api/parent/login", json={"phone": "03001112222", "password": "abcd-1234"})
            self.assertEqual(login_res.status_code, 200)
            sess_res = self.client.get("/api/parent/session")
            self.assertEqual(sess_res.status_code, 200)
            self.assertEqual(sess_res.get_json()["family"]["id"], "fam-session-1")

    def test_signout_can_be_verified_without_reading_family_data(self):
        before = app.app.config.get("ENFORCE_AUTH_IN_TESTS", False)
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with self.client.session_transaction() as session:
                session["parent_family_id"] = "test-family"
                session["parent_sid"] = "signout-verification-fixture"
            with patch.object(app, "_sb_get", side_effect=AssertionError("No family data request")):
                first = self.client.get("/api/parent/session?check=1")
                self.assertEqual(first.status_code, 200)
                self.assertEqual(first.json, {"signed_in": True})
                with patch.object(app, "_is_session_revoked", return_value=True):
                    second = self.client.get("/api/parent/session?check=1")
                self.assertEqual(second.status_code, 401)
                self.assertEqual(second.json, {"signed_in": False})
                self.assertIn("no-store", second.headers["Cache-Control"])
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = before

    def test_parent_login_history_prefers_newer_local_record_over_stale_shared_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "parent_activity.json"
            path.write_text(json.dumps({
                "fixture": {"login_count": 2, "last_login_at": "2026-12-08T07:09:25+00:00"}
            }), encoding="utf-8")
            stale = {
                "fixture": {"login_count": 1, "last_login_at": "2026-12-08T07:08:43+00:00"},
                "other": {"login_count": 1, "last_login_at": "2026-12-07T10:00:00+00:00"},
            }
            with patch.object(app, "PARENT_ACTIVITY_FILE", str(path)), \
                 patch.object(app, "supabase_kv_get", return_value=stale), \
                 patch.object(app, "supabase_kv_set", return_value=False), \
                 patch.object(app, "_parent_activity_recent", {}):
                result = app.load_parent_activity()
                self.assertEqual(result["fixture"]["login_count"], 2)
                self.assertIn("other", result)
                app.record_parent_login("fixture")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["fixture"]["login_count"], 3)
                self.assertIn("other", app.load_parent_activity())

    def test_parent_billing_outage_does_not_block_login_or_clear_existing_cookie(self):
        family = {
            "id": "family-billing-degraded", "guardian_phone": "03001112222",
            "guardian_name": "Test Parent", "password": "DEMO-PASSWORD",
            "students": [], "custom_monthly_fee": 1500,
        }
        billing_ok = False

        def db_get(url, **kwargs):
            if "/families" in url:
                return response([family])
            if "/fee_invoices" in url:
                return response([], ok=billing_ok, status_code=200 if billing_ok else 503)
            return response([])

        with patch.object(app.requests, "get", side_effect=db_get):
            serializer = app.app.session_interface.get_signing_serializer(app.app)
            legacy = serializer.dumps({"_permanent": True, "parent_family_id": family["id"]})
            self.client.set_cookie(app.app.config["SESSION_COOKIE_NAME"], legacy)
            existing = self.client.get("/api/parent/session")
            self.assertEqual(existing.status_code, 200)
            self.assertEqual(existing.json["fee_info"]["status"], "UNAVAILABLE")
            self.assertEqual(existing.json["settings"]["payment_methods"], [])
            new_client = app.app.test_client()
            login = new_client.post("/api/parent/login", json={"phone": "03001112222", "password": "demo-password"})
            self.assertEqual(login.status_code, 200)
            self.assertEqual(login.json["family"]["id"], family["id"])
            billing_ok = True
            for client in (self.client, new_client):
                recovered = client.get("/api/parent/session")
                self.assertEqual(recovered.status_code, 200)
                self.assertNotEqual(recovered.json["fee_info"]["status"], "UNAVAILABLE")
                self.assertFalse(any(m.get("account_number") == "03001234567"
                                     for m in recovered.json["settings"]["payment_methods"]))

    def test_parent_lookup_outage_is_not_reported_as_a_bad_password(self):
        with patch.object(app.requests, "get", return_value=response([], ok=False, status_code=503)):
            login = self.client.post("/api/parent/login", json={"phone": "03001112222", "password": "demo"})
        self.assertEqual(login.status_code, 503)
        self.assertNotIn("Incorrect", login.json["error"])

    def test_parent_attendance_failure_is_not_returned_as_empty_records(self):
        student = {"id": "s1", "family_id": "f1", "class_level": "X"}
        def db_get(url, **kwargs):
            if "/students" in url:
                return response([student])
            if "/attendance" in url:
                return response([], ok=False, status_code=503)
            return response([])
        with self.client.session_transaction() as session:
            session["parent_family_id"] = "f1"
        with patch.object(app.requests, "get", side_effect=db_get):
            result = self.client.get("/api/student/s1/details")
        self.assertEqual(result.status_code, 502)
        self.assertNotIn("attendance", result.json)

    def test_parent_push_retries_transient_rejection_but_not_expired_device(self):
        sub = {"endpoint": "https://push.example/fixture"}
        transient_response = response([], ok=False, status_code=503)
        transient_response.headers = {}
        transient = app.WebPushException("temporary", response=transient_response)
        expired = app.WebPushException("expired", response=response([], ok=False, status_code=410))
        with patch.object(app, "webpush", side_effect=[transient, None]) as send, patch.object(app.time, "sleep"):
            self.assertEqual(app._deliver_single_push(sub, "{}", retry_transient=True)[0], "sent")
            self.assertEqual(send.call_count, 2)
        with patch.object(app, "webpush", side_effect=expired) as send:
            self.assertEqual(app._deliver_single_push(sub, "{}", retry_transient=True)[0], "expired")
            send.assert_called_once()

    def test_prechange_signed_session_cookies_still_work_for_all_roles(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        serializer = app.app.session_interface.get_signing_serializer(app.app)
        family = {
            "id": "legacy-cookie-family",
            "guardian_phone": "03001112222",
            "guardian_name": "Legacy Cookie Parent",
            "password": "OLD-PASSWORD",
            "custom_monthly_fee": 0,
            "students": [],
        }

        def supabase_get(url, **kwargs):
            if "families" in url:
                return response([family])
            if "academy_settings" in url:
                return response([{"online_extra_fee": 200}])
            return response([])

        try:
            with patch.object(app, "ADMIN_PASSWORD", "ADMIN-CHECK-PASSWORD"), \
                 patch.object(app.requests, "get", side_effect=supabase_get):
                old_admin_cookie = serializer.dumps({"_permanent": True, "role": "admin", "teacher_name": "Admin"})
                self.client.set_cookie(app.app.config["SESSION_COOKIE_NAME"], old_admin_cookie)
                self.assertEqual(self.client.get("/api/teachers").status_code, 200)

                old_teacher_cookie = serializer.dumps({"_permanent": True, "role": "teacher", "teacher_name": "Legacy Teacher"})
                self.client.set_cookie(app.app.config["SESSION_COOKIE_NAME"], old_teacher_cookie)
                self.assertEqual(self.client.get("/api/teacher/permissions").status_code, 200)

                old_parent_cookie = serializer.dumps({"_permanent": True, "parent_family_id": "legacy-cookie-family"})
                self.client.set_cookie(app.app.config["SESSION_COOKIE_NAME"], old_parent_cookie)
                parent_session = self.client.get("/api/parent/session")
                self.assertEqual(parent_session.status_code, 200)
                self.assertEqual(parent_session.get_json()["family"]["id"], "legacy-cookie-family")
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_unsaved_attendance_reminder_pings_only_when_hall_still_partial(self):
        students = [
            {"id": "s1", "name": "Ali", "class_level": "Class 5", "hall_name": "Hall 1", "families": {}},
            {"id": "s2", "name": "Sara", "class_level": "Class 5", "hall_name": "Hall 1", "families": {}},
        ]
        att_state = {"rows": [{"student_id": "s1", "status": "ABSENT", "marked_by": "Khadija"}]}

        def supabase_get(url, **kwargs):
            if "/students?" in url:
                return response(students)
            if "/attendance?" in url:
                return response(att_state["rows"])
            return response([])

        teacher_subs = [
            {"teacher_name": "Khadija", "subscription": {"endpoint": "https://push.example/khadija"}},
            {"teacher_name": "Abdullah", "subscription": {"endpoint": "https://push.example/abdullah"}},
        ]

        with patch.object(app.requests, "get", side_effect=supabase_get), \
             patch.object(app, "load_teacher_push_subscriptions", return_value=teacher_subs), \
             patch.object(app, "VAPID_PUBLIC_KEY", "pub"), \
             patch.object(app, "VAPID_PRIVATE_KEY", "priv"), \
             patch.object(app, "webpush") as mock_push:
            # Hall 1 is Partial (1/2) -> pings Khadija ONLY (not Abdullah)
            r1 = app.check_and_ping_unsaved_attendance("2026-12-06", "Khadija")
            self.assertEqual(r1["sent"], 1)
            self.assertEqual(r1["partial_halls"], ["Hall 1"])
            self.assertEqual(mock_push.call_count, 1)
            self.assertEqual(mock_push.call_args.kwargs["subscription_info"]["endpoint"], "https://push.example/khadija")

            # Once Hall 1 is completely saved (2/2) -> sends NOTHING
            att_state["rows"].append({"student_id": "s2", "status": "PRESENT", "marked_by": "Khadija"})
            r2 = app.check_and_ping_unsaved_attendance("2026-12-06", "Khadija")
            self.assertEqual(r2["sent"], 0)
            self.assertEqual(r2["skipped"], "all_saved")
            self.assertEqual(mock_push.call_count, 1)

    def test_draft_attendance_reports_draft_status_in_attendance_and_hall_status(self):
        students = [
            {"id": "s1", "name": "Ali", "class_level": "Class 5", "hall_name": "Hall 1", "families": {}},
            {"id": "s2", "name": "Sara", "class_level": "Class 5", "hall_name": "Hall 1", "families": {}},
        ]
        att_state = {
            "rows": [
                {"student_id": "s1", "status": "ABSENT", "marked_by": "[DRAFT] Khadija"},
                {"student_id": "s2", "status": "PRESENT", "marked_by": "[DRAFT] Khadija"},
            ]
        }

        def supabase_get(url, **kwargs):
            if "/students?" in url:
                return response(students)
            if "/attendance?" in url:
                return response(att_state["rows"])
            return response([])

        with patch.object(app.requests, "get", side_effect=supabase_get):
            att_res = self.client.get("/api/attendance?date=2026-12-07&hall=Hall+1")
            self.assertEqual(att_res.status_code, 200)
            rows = att_res.get_json()
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(r["is_draft"] for r in rows))
            self.assertTrue(all(not r["saved"] for r in rows))

            hs_res = self.client.get("/api/attendance/hall-status?date=2026-12-07")
            self.assertEqual(hs_res.status_code, 200)
            hall1 = next(h for h in hs_res.get_json()["halls"] if h["hall_name"] == "Hall 1")
            self.assertEqual(hall1["status"], "DRAFT")
            self.assertEqual(hall1["draft"], 2)
            self.assertEqual(hall1["saved"], 0)

            # Once finalized (no [DRAFT] prefix), hall status becomes DONE and saved=True
            att_state["rows"] = [
                {"student_id": "s1", "status": "ABSENT", "marked_by": "Khadija"},
                {"student_id": "s2", "status": "PRESENT", "marked_by": "Khadija"},
            ]
            att_final = self.client.get("/api/attendance?date=2026-12-07&hall=Hall+1").get_json()
            self.assertTrue(all(r["saved"] and not r["is_draft"] for r in att_final))
            hall1_final = next(
                h for h in self.client.get("/api/attendance/hall-status?date=2026-12-07").get_json()["halls"]
                if h["hall_name"] == "Hall 1"
            )
            self.assertEqual(hall1_final["status"], "DONE")
            self.assertEqual(hall1_final["draft"], 0)
            self.assertEqual(hall1_final["saved"], 2)

    def test_dynamic_classes_crud(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "CLASSES_FILE", str(Path(directory) / "classes.json")):
                with patch.object(app.requests, "patch", return_value=response([])):
                    r_get = self.client.get("/api/classes")
                    self.assertEqual(r_get.status_code, 200)
                    self.assertIn("Class 9", r_get.get_json()["classes"])

                    r_add = self.client.post("/api/classes", json={"name": "O-Level"})
                    self.assertEqual(r_add.status_code, 201)
                    self.assertIn("O-Level", r_add.get_json()["classes"])

                    r_ren = self.client.patch("/api/classes", json={"old_name": "O-Level", "new_name": "Cambridge O-Level"})
                    self.assertEqual(r_ren.status_code, 200)
                    self.assertIn("Cambridge O-Level", r_ren.get_json()["classes"])
                    self.assertNotIn("O-Level", r_ren.get_json()["classes"])

                    r_del = self.client.delete("/api/classes", json={"name": "Cambridge O-Level"})
                    self.assertEqual(r_del.status_code, 200)
                    self.assertNotIn("Cambridge O-Level", r_del.get_json()["classes"])

    def test_teacher_sunday_permission_blocks_teacher_when_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "SUNDAY_SCHEDULE_FILE", str(Path(directory) / "sun.json")), \
                 patch.object(app, "TEACHER_PERMISSIONS_FILE", str(Path(directory) / "perms.json")):
                # Disable teacher permission
                app.save_teacher_permissions({"allow_teacher_sunday_schedule": False})
                with self.client.session_transaction() as sess:
                    sess["role"] = "teacher"
                    sess["teacher_name"] = "Legacy Teacher"
                blocked = self.client.post("/api/sunday-schedule", json={"date": "2026-12-06", "classes": ["Class 9"]})
                self.assertEqual(blocked.status_code, 403)

                # Re-enable teacher permission
                app.save_teacher_permissions({"allow_teacher_sunday_schedule": True})
                allowed = self.client.post("/api/sunday-schedule", json={"date": "2026-12-06", "classes": ["Class 9"]})
                self.assertEqual(allowed.status_code, 201)

    def test_kv_teacher_hall_isolation_and_legacy_teacher_never_logged_out(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "TEACHERS_FILE", str(Path(directory) / "teachers.json")), \
                 patch.object(app, "HALLS_FILE", str(Path(directory) / "halls.json")), \
                 patch.object(app, "ADMIN_PASSWORD", "admin123"), \
                 patch.object(app, "TEACHER_PASSWORD", "teach123"), \
                 patch.dict(app.app.config, {"ENFORCE_AUTH_IN_TESTS": True}):
                # Admin creates a Hall 2-only teacher
                with self.client.session_transaction() as sess:
                    sess["role"] = "admin"
                created = self.client.post("/api/teachers", json={
                    "name": "Sir Bilal",
                    "phone": "03001112233",
                    "password": "my-secret-pw",
                    "halls": ["Hall 2"],
                    "subjects": ["Math", "Physics"],
                })
                self.assertEqual(created.status_code, 201)
                tid = created.get_json()["id"]

                # KV teacher logs in with phone + password
                login_res = self.client.post("/login", data={
                    "role": "teacher",
                    "phone": "03001112233",
                    "password": "my-secret-pw",
                })
                self.assertEqual(login_res.status_code, 302)

                # KV teacher only sees Hall 2 in /api/halls
                with patch.object(app.requests, "get", return_value=response([{"hall_name": "Hall 1"}, {"hall_name": "Hall 2"}])):
                    halls_res = self.client.get("/api/halls")
                    self.assertEqual(halls_res.status_code, 200)
                    self.assertEqual(halls_res.get_json()["halls"], ["Hall 2"])

                # Deactivating KV teacher immediately locks them out
                teachers = app.load_teachers()
                teachers[0]["is_active"] = False
                app.save_teachers(teachers)
                locked_res = self.client.get("/api/halls")
                self.assertEqual(locked_res.status_code, 401)

                # Meanwhile, an existing legacy teacher session (without teacher_id) is NEVER logged out and sees all halls
                with self.client.session_transaction() as sess:
                    sess.clear()
                    sess["role"] = "teacher"
                    sess["teacher_name"] = "Existing Teacher"
                with patch.object(app.requests, "get", return_value=response([{"hall_name": "Hall 1"}, {"hall_name": "Hall 2"}])):
                    legacy_halls = self.client.get("/api/halls")
                    self.assertEqual(legacy_halls.status_code, 200)
                    self.assertEqual(legacy_halls.get_json()["halls"], ["Hall 1", "Hall 2"])

    def test_teacher_attendance_rejects_mixed_halls_without_saving_anything(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with self.client.session_transaction() as sess:
                sess["role"] = "teacher"
                sess["teacher_name"] = "Hall A Teacher"
            with patch.object(app, "_get_allowed_teacher_halls", return_value={"Hall A"}), \
                 patch.object(app.requests, "get", return_value=response([
                     {"id": "student-a", "hall_name": "Hall A"},
                     {"id": "student-b", "hall_name": "Hall B"},
                 ])), \
                 patch.object(app.requests, "post") as post_request:
                result = self.client.post("/api/attendance?date=2026-12-07", json={
                    "records": [
                        {"student_id": "student-a", "status": "PRESENT"},
                        {"student_id": "student-b", "status": "ABSENT"},
                    ]
                })
            self.assertEqual(result.status_code, 403)
            post_request.assert_not_called()
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_teacher_assigned_both_halls_can_mark_attendance_in_both(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with self.client.session_transaction() as sess:
                sess["role"] = "teacher"
                sess["teacher_name"] = "Dual Hall Teacher"
            with patch.object(app, "_get_allowed_teacher_halls", return_value={"Hall A", "Hall B"}), \
                 patch.object(app.requests, "get", return_value=response([
                     {"id": "student-a", "hall_name": "Hall A"},
                     {"id": "student-b", "hall_name": "Hall B"},
                 ])), \
                 patch.object(app.requests, "post", return_value=response([])) as post_request:
                result = self.client.post("/api/attendance?date=2026-12-07", json={
                    "records": [
                        {"student_id": "student-a", "status": "PRESENT"},
                        {"student_id": "student-b", "status": "ABSENT"},
                    ]
                })
            self.assertEqual(result.status_code, 200)
            self.assertEqual(len(post_request.call_args.kwargs["json"]), 2)
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_teacher_cannot_view_or_edit_names_for_student_outside_assigned_halls(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with self.client.session_transaction() as sess:
                sess["role"] = "teacher"
                sess["teacher_name"] = "Hall A Teacher"
            with patch.object(app, "_get_allowed_teacher_halls", return_value={"Hall A"}), \
                 patch.object(app.requests, "get", return_value=response([{
                     "id": "student-b",
                     "family_id": "family-b",
                     "hall_name": "Hall B",
                     "families": {"guardian_name": "Family B"},
                 }])), \
                 patch.object(app.requests, "patch") as patch_request:
                details = self.client.get("/api/student/student-b/details")
                edit = self.client.patch("/api/teacher/edit-names", json={
                    "student_id": "student-b",
                    "family_id": "family-b",
                    "student_name": "Updated Student",
                    "guardian_name": "Updated Family",
                })
            self.assertEqual(details.status_code, 403)
            self.assertEqual(edit.status_code, 403)
            patch_request.assert_not_called()
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False

    def test_multi_sibling_admission_and_custom_password(self):
        posted_students = []

        def fake_post(url, **kwargs):
            if "/families" in url:
                return response([{**kwargs["json"], "id": "fam-multi"}], status_code=201)
            if "/students" in url:
                posted_students.append(kwargs["json"])
                return response([{**kwargs["json"], "id": f"std-{len(posted_students)}"}], status_code=201)
            return response([])

        with patch.object(app.requests, "get", return_value=response([])), \
             patch.object(app.requests, "post", side_effect=fake_post):
            res = self.client.post("/api/families", json={
                "guardian_name": "Mr. Tariq",
                "guardian_phone": "03009998877",
                "custom_monthly_fee": 9000,
                "custom_due_day": 5,
                "password": "CUSTOM-99",
                "students": [
                    {"name": "Ali", "class_level": "Class 9", "hall_name": "Hall 1"},
                    {"name": "Sara", "class_level": "Class 6", "hall_name": "Hall 2"},
                ],
            })
            self.assertEqual(res.status_code, 201)
            body = res.get_json()
            self.assertEqual(body["password"], "CUSTOM-99")
            self.assertEqual(len(posted_students), 2)
            self.assertEqual(posted_students[0]["password"], "CUSTOM-99")
            self.assertEqual(posted_students[1]["password"], "CUSTOM-99")

    def test_flexible_payment_methods_and_masked_whatsapp_config(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "PAYMENT_METHODS_FILE", str(Path(directory) / "pm.json")), \
                 patch.object(app, "WHATSAPP_CONFIG_FILE", str(Path(directory) / "wa.json")), \
                 patch.object(app.requests, "patch", return_value=response([{"id": 1, "online_extra_fee": 150}])), \
                 patch.object(app.requests, "get", return_value=response([{"id": 1, "online_extra_fee": 150}])):
                save_res = self.client.post("/api/settings", json={
                    "payment_methods": [
                        {"id": "cash", "code": "CASH", "label": "Cash", "extra_fee": 0, "enabled": True},
                        {"id": "pm-bank", "code": "BANK", "label": "Meezan Bank", "account_title": "PEMS", "account_number": "PK12MEZN0001", "extra_fee": 0, "enabled": True},
                    ],
                    "whatsapp_config": {
                        "enabled": False,
                        "phone_number_id": "12345",
                        "access_token": "EAAGsupersecret9876",
                        "template_name": "fee_reminder",
                    },
                })
                self.assertEqual(save_res.status_code, 200)
                wa = save_res.get_json()["whatsapp_config"]
                self.assertTrue(wa["has_access_token"])
                self.assertEqual(wa["access_token_masked"], "••••9876")
                self.assertNotIn("EAAGsupersecret", json.dumps(wa))

    def test_friendly_error_handlers_for_timeout(self):
        with patch.object(app.requests, "get", side_effect=app.requests.exceptions.Timeout("timed out")):
            res = self.client.get("/api/settings")
            self.assertEqual(res.status_code, 504)
            self.assertIn("timed out", res.get_json()["error"].lower())

    def test_123456_banned_stranger_enumeration_blocked_and_admin_only_password_visibility(self):
        # 1. Weak 123456 password cannot be set on family create/update or used as default login backdoor
        bad_create = self.client.post(
            "/api/families",
            json={"guardian_name": "Fam", "guardian_phone": "03009998877", "password": "123456"},
        )
        self.assertEqual(bad_create.status_code, 400)
        bad_patch = self.client.patch("/api/families/fam-1", json={"password": "123456"})
        self.assertEqual(bad_patch.status_code, 400)

        fam_blank_pw = {
            "id": "fam-blank",
            "guardian_phone": "03005556677",
            "guardian_name": "Blank Pw Family",
            "password": "",
            "students": [],
        }
        with patch.object(app.requests, "get", return_value=response([fam_blank_pw])):
            backdoor_try = self.client.post(
                "/api/parent/login",
                json={"phone": "03005556677", "password": "123456"},
            )
        self.assertEqual(backdoor_try.status_code, 401)

        # 2. Stranger phone enumeration blocked: unknown phone and wrong password return identical 401 + message
        fam_real = {
            "id": "fam-real",
            "guardian_phone": "03001112233",
            "guardian_name": "Real Family",
            "password": "K7M4-P9X2",
            "students": [],
        }
        with patch.object(app.requests, "get", return_value=response([])):
            unknown_phone_res = self.client.post(
                "/api/parent/login",
                json={"phone": "03009990000", "password": "WRONG-PW"},
            )
        with patch.object(app.requests, "get", return_value=response([fam_real])):
            wrong_pw_res = self.client.post(
                "/api/parent/login",
                json={"phone": "03001112233", "password": "WRONG-PW"},
            )
        self.assertEqual(unknown_phone_res.status_code, 401)
        self.assertEqual(wrong_pw_res.status_code, 401)
        self.assertEqual(unknown_phone_res.get_json()["error"], wrong_pw_res.get_json()["error"])

        # 3. Admin can still see student/family passwords, while Teacher cannot see them
        student_rows = [{"id": "s1", "name": "Ali", "class_level": "Class 5", "hall_name": "Hall 1", "password": "K7M4-P9X2"}]
        with self.client.session_transaction() as sess:
            sess["role"] = "admin"
        with patch.object(app.requests, "get", return_value=response(student_rows)):
            admin_students = self.client.get("/api/students").get_json()
        self.assertEqual(admin_students[0]["password"], "K7M4-P9X2")

        with self.client.session_transaction() as sess:
            sess["role"] = "teacher"
            sess["teacher_name"] = "Amina"
        with patch.object(app.requests, "get", return_value=response(student_rows)):
            teacher_students = self.client.get("/api/students").get_json()
        self.assertNotIn("password", teacher_students[0])

    def test_parent_plaintext_password_lazily_migrates_and_migrated_login_works(self):
        key = app.Fernet.generate_key().decode("ascii")
        student = {"id": "student-1", "password": "K7M4-P9X2", "is_active": True}
        family = {
            "id": "family-1",
            "guardian_phone": "03001112233",
            "guardian_name": "Test Family",
            "password": "K7M4-P9X2",
            "custom_monthly_fee": 0,
            "students": [student],
        }
        schema_state = {
            "families": {"available": None, "checked_at": 0.0},
            "students": {"available": None, "checked_at": 0.0},
        }
        with patch.object(app, "PASSWORD_ENC_KEY", key), \
             patch.object(app, "_password_schema_state", schema_state), \
             patch.object(app.requests, "get", return_value=response([family])), \
             patch.object(app.requests, "patch", return_value=response([])) as patch_request:
            login = self.client.post("/api/parent/login", json={
                "phone": "03001112233", "password": "k7m4-p9x2",
            })

        self.assertEqual(login.status_code, 200)
        self.assertEqual(patch_request.call_count, 2)
        self.assertEqual(family["password"], "")
        self.assertEqual(student["password"], "")
        self.assertTrue(app.check_password_hash(family["password_hash"], "K7M4-P9X2"))
        self.assertEqual(app.Fernet(key.encode()).decrypt(family["password_encrypted"].encode()).decode(), "K7M4-P9X2")

        with patch.object(app, "PASSWORD_ENC_KEY", key), \
             patch.object(app.requests, "get", return_value=response([family])):
            wrong = self.client.post("/api/parent/login", json={
                "phone": "03001112233", "password": "WRONG-PASSWORD",
            })
        self.assertEqual(wrong.status_code, 401)

        with patch.object(app, "PASSWORD_ENC_KEY", key), \
             patch.object(app, "load_push_subscriptions", return_value=[]), \
             patch.object(app, "load_parent_activity", return_value={}), \
             patch.object(app.requests, "get", return_value=response([family])):
            admin_view = self.client.get("/api/families").get_json()[0]
        self.assertEqual(admin_view["password"], "K7M4-P9X2")
        self.assertNotIn("password_hash", admin_view)
        self.assertNotIn("password_encrypted", admin_view)

    def test_password_migration_falls_back_when_columns_are_not_installed(self):
        record = {"id": "family-1", "password": "OLD-PASSWORD"}
        schema_state = {
            "families": {"available": None, "checked_at": 0.0},
            "students": {"available": None, "checked_at": 0.0},
        }
        missing_columns = response({}, ok=False, status_code=400)
        missing_columns.text = "Could not find password_hash column in schema cache"
        with patch.object(app, "PASSWORD_ENC_KEY", app.Fernet.generate_key().decode("ascii")), \
             patch.object(app, "_password_schema_state", schema_state), \
             patch.object(app.requests, "patch", return_value=missing_columns):
            migrated = app._migrate_password_record("families", record)
        self.assertFalse(migrated)
        self.assertEqual(record["password"], "OLD-PASSWORD")
        self.assertNotIn("password_hash", record)

    def test_whatsapp_unconfigured_log_never_contains_password(self):
        secret = "THIS-MUST-NOT-APPEAR"
        with patch.object(app.os, "getenv", return_value=""), \
             self.assertLogs(level="INFO") as captured:
            app.send_whatsapp("03001112233", secret, family_id="family-1")
        output = "\n".join(captured.output)
        self.assertIn("WhatsApp not configured, message not sent", output)
        self.assertIn("family-1", output)
        self.assertNotIn(secret, output)

    def test_staff_login_rate_limiting_and_csrf_headers_never_logout_live_sessions(self):
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        app.app.config["ENFORCE_RATE_LIMIT_IN_TESTS"] = True
        app._login_attempts.clear()
        try:
            with patch.object(app, "ADMIN_PASSWORD", "ADM-STRONG-99"):
                # Pre-existing live Parent and Teacher sessions stay logged in and untouched
                with self.client.session_transaction() as sess:
                    sess["parent_family_id"] = "fam-live-1"
                    sess["role"] = "teacher"
                    sess["teacher_name"] = "Amina"

                # Cross-site CSRF attempt on /logout is blocked without logging out the live session!
                csrf_logout = self.client.get("/logout", headers={"Sec-Fetch-Site": "cross-site"})
                self.assertEqual(csrf_logout.status_code, 403)
                csrf_origin = self.client.post(
                    "/api/parent/logout",
                    headers={"Origin": "https://evil-site.example"},
                )
                self.assertEqual(csrf_origin.status_code, 403)

                # Verify live parent session and teacher session are still active!
                fam_live = {
                    "id": "fam-live-1",
                    "guardian_name": "Live Parent",
                    "guardian_phone": "03001234567",
                    "password": "ABCD-9999",
                    "custom_monthly_fee": 5000,
                    "custom_due_day": 10,
                    "students": [],
                }
                with patch.object(app.requests, "get", side_effect=lambda u, **kw: response([fam_live]) if "/families" in u else response([])):
                    live_parent_res = self.client.get("/api/parent/session")
                self.assertEqual(live_parent_res.status_code, 200)
                self.assertEqual(live_parent_res.headers.get("X-Frame-Options"), "DENY")
                self.assertEqual(live_parent_res.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertIn("frame-ancestors 'none'", live_parent_res.headers.get("Content-Security-Policy", ""))
                self.assertEqual(self.client.get("/teacher").status_code, 200)

                # Brute-forcing /login triggers 429 after 15 failed attempts
                for _ in range(15):
                    r = self.client.post("/login", data={"role": "admin", "password": "wrong"})
                    self.assertEqual(r.status_code, 401)
                blocked = self.client.post("/login", data={"role": "admin", "password": "wrong"})
                self.assertEqual(blocked.status_code, 429)
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False
            app.app.config["ENFORCE_RATE_LIMIT_IN_TESTS"] = False
            app._login_attempts.clear()

    def test_rate_limiter_ignores_spoofed_forwarded_ip_and_scopes_parent_phone(self):
        app.app.config["ENFORCE_RATE_LIMIT_IN_TESTS"] = True
        app._login_attempts.clear()
        try:
            with patch.object(app, "ADMIN_PASSWORD", "ADMIN-TEST-PASSWORD"):
                for index in range(15):
                    result = self.client.post(
                        "/login",
                        data={"role": "admin", "password": "wrong"},
                        headers={"X-Forwarded-For": f"198.51.100.{index + 1}"},
                    )
                    self.assertEqual(result.status_code, 401)
                blocked = self.client.post(
                    "/login",
                    data={"role": "admin", "password": "wrong"},
                    headers={"X-Forwarded-For": "203.0.113.99"},
                )
                self.assertEqual(blocked.status_code, 429)

            app._login_attempts.clear()
            with patch.object(app.requests, "get", return_value=response([])):
                for index in range(15):
                    result = self.client.post(
                        "/api/parent/login",
                        json={"phone": "03001112233", "password": "wrong"},
                        headers={"X-Forwarded-For": f"192.0.2.{index + 1}"},
                    )
                    self.assertEqual(result.status_code, 401)
                different_parent = self.client.post(
                    "/api/parent/login",
                    json={"phone": "03004445566", "password": "wrong"},
                    headers={"X-Forwarded-For": "203.0.113.88"},
                )
            self.assertEqual(different_parent.status_code, 401)
            parent_keys = [key for key in app._login_attempts if key.startswith("parent:")]
            self.assertEqual(len(parent_keys), 2)

            stale_key = "parent:127.0.0.1:stale"
            app._login_attempts[stale_key] = [app.time.time() - 301]
            with patch.object(app.requests, "get", return_value=response([])):
                self.client.post(
                    "/api/parent/login",
                    json={"phone": "03004445566", "password": "wrong"},
                )
            self.assertNotIn(stale_key, app._login_attempts)
        finally:
            app.app.config["ENFORCE_RATE_LIMIT_IN_TESTS"] = False
            app._login_attempts.clear()

    def test_parent_notification_prompts_are_inline_and_never_send_test_push(self):
        html = (Path(__file__).resolve().parent / "templates" / "parent_portal.html").read_text(encoding="utf-8")
        self.assertNotIn("modal-push-nudge", html)
        self.assertNotIn("/api/parent/push/test-self", html)
        self.assertNotIn("Send test alert", html)
        self.assertIn('id="push-banner-btn"', html)
        self.assertIn('id="parent-notification-feedback"', html)
        self.assertIn("Couldn’t turn on notifications", html)
        self.assertIn("Notifications could not be refreshed.", html)

    def test_fast_push_subscribe_and_embedded_vapid_for_unsubscribed_parents(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            temp_subs = str(Path(tmp_dir) / "push_subscriptions.json")
            with patch.object(app, "PUSH_SUBS_FILE", temp_subs), \
                 patch.object(app, "VAPID_PUBLIC_KEY", "VAPID-FAST-KEY-123"), \
                 patch.object(app, "VAPID_PRIVATE_KEY", "VAPID-PRIV-123"):
                page = self.client.get("/parent")
                self.assertEqual(page.status_code, 200)
                html = page.get_data(as_text=True)
                # Embedded VAPID key avoids extra HTTP round-trip on notification enable
                self.assertIn("VAPID-FAST-KEY-123", html)
                # Use a non-blocking banner rather than opening a modal.
                self.assertIn("push-optin-banner", html)
                self.assertIn("checkPushNotificationBanner();", html)

                with self.client.session_transaction() as sess:
                    sess["parent_family_id"] = "fam-fast-1"
                # Unsubscribed check returns subscribed=False quickly
                st_before = self.client.post(
                    "/api/parent/push/status",
                    json={"endpoint": "https://push.example/fast-1"},
                )
                self.assertEqual(st_before.status_code, 200)
                self.assertFalse(st_before.get_json()["subscribed"])

                # Subscribe succeeds without extra full-database reload
                with patch.object(app, "load_push_subscriptions", side_effect=AssertionError("Should not reload all subs on subscribe!")):
                    sub_res = self.client.post(
                        "/api/parent/push/subscribe",
                        json={
                            "family_id": "fam-fast-1",
                            "subscription": {"endpoint": "https://push.example/fast-1", "keys": dict(VALID_PUSH_KEYS)},
                        },
                    )
                self.assertEqual(sub_res.status_code, 201)
                self.assertTrue(sub_res.get_json()["success"])

                st_after = self.client.post(
                    "/api/parent/push/status",
                    json={"endpoint": "https://push.example/fast-1"},
                )
                self.assertTrue(st_after.get_json()["subscribed"])

    def test_h21_auth_fails_closed_in_production_when_passwords_missing(self):
        orig_testing = app.app.config.get("TESTING")
        try:
            app.app.config["TESTING"] = False
            with patch.dict(app.os.environ, {"RENDER": "true"}, clear=False), \
                 patch.object(app, "ADMIN_PASSWORD", ""), \
                 patch.object(app, "TEACHER_PASSWORD", ""), \
                 patch.object(app, "TEACHER_ACCOUNTS", ""), \
                 patch.object(app, "load_teachers", return_value=[]):
                self.assertTrue(app._auth_enabled())
                api_res = self.client.get("/api/families")
                self.assertEqual(api_res.status_code, 401)
                page_res = self.client.get("/")
                self.assertEqual(page_res.status_code, 302)
                self.assertIn("/login", page_res.headers.get("Location", ""))
        finally:
            app.app.config["TESTING"] = orig_testing

    def test_h20_session_revocation_on_logout_and_staff_idle_timeout_preserves_legacy_cookies(self):
        app._revoked_sessions.clear()
        app.app.config["ENFORCE_AUTH_IN_TESTS"] = True
        try:
            with patch.object(app, "ADMIN_PASSWORD", "ADMIN-SECRET-H20"), \
                 patch.object(app, "TEACHER_PASSWORD", "TEACHER-SECRET-H20"):
                # 1. Admin login stamps sid + last_seen_ts; logout revokes sid so replaying old cookie fails
                login_res = self.client.post("/login", data={"role": "admin", "password": "ADMIN-SECRET-H20"})
                self.assertEqual(login_res.status_code, 302)
                with self.client.session_transaction() as sess:
                    admin_sid = sess.get("sid")
                    self.assertTrue(admin_sid)
                    self.assertTrue(sess.get("last_seen_ts"))
                logout_res = self.client.get("/logout")
                self.assertEqual(logout_res.status_code, 302)
                self.assertTrue(app._is_session_revoked(admin_sid))

                # Replay pre-logout admin session with revoked sid
                with self.client.session_transaction() as sess:
                    sess["role"] = "admin"
                    sess["sid"] = admin_sid
                    sess["last_seen_ts"] = int(app.time.time())
                replayed = self.client.get("/api/families")
                self.assertEqual(replayed.status_code, 401)

                # 2. Idle timeout expires stale admin (>7d) and teacher (>30d) sessions
                with self.client.session_transaction() as sess:
                    sess.clear()
                    sess["role"] = "admin"
                    sess["sid"] = "fresh-admin-sid"
                    sess["last_seen_ts"] = int(app.time.time()) - (8 * 86400)
                expired_admin = self.client.get("/api/families")
                self.assertEqual(expired_admin.status_code, 401)

                with self.client.session_transaction() as sess:
                    sess.clear()
                    sess["role"] = "teacher"
                    sess["sid"] = "fresh-teacher-sid"
                    sess["last_seen_ts"] = int(app.time.time()) - (31 * 86400)
                expired_teacher = self.client.get("/api/halls")
                self.assertEqual(expired_teacher.status_code, 401)

                # 3. Parent login + logout revokes parent_sid
                fam_row = {"id": "fam-h20", "guardian_name": "Ali", "guardian_phone": "03001234567", "password": "PEMS-H20"}
                with patch.object(app.requests, "get", return_value=response([fam_row])), \
                     patch.object(app, "record_parent_login", return_value=None):
                    p_login = self.client.post("/api/parent/login", json={"phone": "03001234567", "password": "PEMS-H20"})
                    self.assertEqual(p_login.status_code, 200)
                with self.client.session_transaction() as sess:
                    parent_sid = sess.get("parent_sid")
                    self.assertTrue(parent_sid)
                p_logout = self.client.post("/api/parent/logout")
                self.assertEqual(p_logout.status_code, 200)
                self.assertTrue(app._is_session_revoked(parent_sid))

                # Replay pre-logout parent session with revoked parent_sid
                with self.client.session_transaction() as sess:
                    sess["parent_family_id"] = "fam-h20"
                    sess["parent_sid"] = parent_sid
                replayed_parent = self.client.get("/api/parent/notifications")
                self.assertEqual(replayed_parent.status_code, 401)

                # 4. Legacy pre-deploy cookies WITHOUT sid / parent_sid / last_seen_ts keep working (ZERO live logouts!)
                with self.client.session_transaction() as sess:
                    sess.clear()
                    sess["role"] = "admin"
                with patch.object(app.requests, "get", return_value=response([])):
                    legacy_admin = self.client.get("/api/families")
                    self.assertEqual(legacy_admin.status_code, 200)

                with self.client.session_transaction() as sess:
                    sess.clear()
                    sess["parent_family_id"] = "fam-h20"
                with patch.object(app.requests, "get", return_value=response([])):
                    legacy_parent = self.client.get("/api/parent/notifications")
                self.assertEqual(legacy_parent.status_code, 200)
        finally:
            app.app.config["ENFORCE_AUTH_IN_TESTS"] = False
            app._revoked_sessions.clear()

    def test_c9_input_validation_helpers_and_write_routes(self):
        # Non-dict JSON body rejected cleanly with 400
        res_null = self.client.post("/api/families", data="null", content_type="application/json")
        self.assertEqual(res_null.status_code, 400)

        # Negative / oversized fee and invalid due day rejected on family creation
        res_neg_fee = self.client.post(
            "/api/families",
            json={"guardian_name": "Test Family", "custom_monthly_fee": -500},
        )
        self.assertEqual(res_neg_fee.status_code, 400)

        res_huge_fee = self.client.post(
            "/api/families",
            json={"guardian_name": "Test Family", "custom_monthly_fee": 99999999},
        )
        self.assertEqual(res_huge_fee.status_code, 400)

        res_bad_due = self.client.post(
            "/api/families",
            json={"guardian_name": "Test Family", "custom_due_day": 99},
        )
        self.assertEqual(res_bad_due.status_code, 400)

        # Oversized guardian_name rejected
        res_long_name = self.client.post(
            "/api/families",
            json={"guardian_name": "A" * 200},
        )
        self.assertEqual(res_long_name.status_code, 400)

        # Invalid subjects_mode rejected on student creation
        res_bad_stu = self.client.post(
            "/api/students",
            json={"family_id": "fam-1", "name": "Sara", "class_level": "Class 5", "subjects_mode": "INVALID"},
        )
        self.assertEqual(res_bad_stu.status_code, 400)

        # Negative/non-numeric amount on receive-cash rejected
        res_bad_amt = self.client.post(
            "/api/fees/receive-cash",
            json={"family_id": "fam-1", "amount_paid": -100},
        )
        self.assertEqual(res_bad_amt.status_code, 400)

        # Oversized announcement message rejected
        res_bad_ann = self.client.post(
            "/api/announcements",
            json={"title": "Notice", "message": "X" * 5000},
        )
        self.assertEqual(res_bad_ann.status_code, 400)

        # Quiz with total_marks <= 0 or > 10000 rejected
        res_bad_quiz = self.client.post(
            "/api/quizzes",
            json={"title": "Math Quiz", "class_level": "Class 5", "subject": "Math", "total_marks": 0},
        )
        self.assertEqual(res_bad_quiz.status_code, 400)

        # Quiz score out of bounds (< 0) rejected
        res_neg_score = self.client.post(
            "/api/quizzes/quiz-1/scores",
            json={"scores": [{"student_id": "stu-1", "marks_obtained": -5}]},
        )
        self.assertEqual(res_neg_score.status_code, 400)

    def test_h22_admin_onboarding_token_validation_and_error_masking(self):
        with patch.object(app, "ADMIN_TOKEN", "SUPER-SECRET-ADMIN-TOKEN"):
            # Missing token -> 401
            r_no_tok = self.client.post("/api/admin/create-family-student", json={})
            self.assertEqual(r_no_tok.status_code, 401)

            # Wrong token -> 401
            r_bad_tok = self.client.post(
                "/api/admin/create-family-student",
                headers={"X-Admin-Token": "WRONG"},
                json={},
            )
            self.assertEqual(r_bad_tok.status_code, 401)

            # Invalid payload -> 400
            r_bad_body = self.client.post(
                "/api/admin/create-family-student",
                headers={"X-Admin-Token": "SUPER-SECRET-ADMIN-TOKEN"},
                json={"guardian_name": "", "students": [{"first_name": "Bilal", "class_level": "Class 5"}]},
            )
            self.assertEqual(r_bad_body.status_code, 400)

            # Upstream Supabase failure must NOT leak raw upstream text
            err_resp = Mock(ok=False, status_code=500, json=lambda: {"error": "SECRET_DB_STACKTRACE_XYZ"}, text="SECRET_DB_STACKTRACE_XYZ")
            with patch.object(app.requests, "post", return_value=err_resp):
                r_err = self.client.post(
                    "/api/admin/create-family-student",
                    headers={"X-Admin-Token": "SUPER-SECRET-ADMIN-TOKEN"},
                    json={"guardian_name": "Imran", "students": [{"first_name": "Bilal", "class_level": "Class 5"}]},
                )
            self.assertEqual(r_err.status_code, 502)
            self.assertNotIn("SECRET_DB_STACKTRACE_XYZ", r_err.get_data(as_text=True))

            # Valid payload succeeds with 201
            fam_created = response([{"id": "fam-onb-1", "guardian_name": "Imran"}], status_code=201)
            stu_created = response([{"id": "stu-onb-1", "name": "Bilal"}], status_code=201)
            with patch.object(app.requests, "post", side_effect=[fam_created, stu_created]), \
                 patch.object(app, "send_whatsapp", return_value=None):
                r_ok = self.client.post(
                    "/api/admin/create-family-student",
                    headers={"X-Admin-Token": "SUPER-SECRET-ADMIN-TOKEN"},
                    json={
                        "guardian_name": "Imran",
                        "guardian_phone": "03001234567",
                        "fee": 3500,
                        "students": [{"first_name": "Bilal", "class_level": "Class 5"}],
                    },
                )
            self.assertEqual(r_ok.status_code, 201)
            self.assertEqual(r_ok.get_json()["family_id"], "fam-onb-1")
            self.assertEqual(r_ok.get_json()["student_ids"], ["stu-onb-1"])

    def test_h23_h27_no_interpolated_inline_handlers_and_csp_connect_origins(self):
        import re
        inline_pattern = re.compile(r'on(click|change|input|submit)="[^"]*\$\{')
        for tpl_name in ("index.html", "teacher_portal.html"):
            tpl_text = (Path(__file__).resolve().parent / "templates" / tpl_name).read_text(encoding="utf-8")
            matches = inline_pattern.findall(tpl_text)
            self.assertEqual(matches, [], f"Found interpolated inline event handlers in {tpl_name}")

        index_text = (Path(__file__).resolve().parent / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertIn("${escapeHtml(item.class_level)}", index_text)
        self.assertIn('${escapeHtml(item.guardian_name || "N/A")}', index_text)
        self.assertIn('${escapeHtml(item.guardian_phone || "")}', index_text)

        res = self.client.get("/login")
        csp = res.headers.get("Content-Security-Policy-Report-Only", "")
        self.assertIn("https://cdn.tailwindcss.com", csp)
        self.assertIn("https://cdnjs.cloudflare.com", csp)

    def test_get_families_does_not_block_on_sync_password_migration(self):
        key = app.Fernet.generate_key().decode("ascii")
        legacy_student = {"id": "stu-bg-1", "name": "Sara", "password": "K7M4-P9X2", "is_active": True}
        legacy_family = {
            "id": "fam-bg-1",
            "guardian_name": "Tariq",
            "guardian_phone": "03009998877",
            "password": "K7M4-P9X2",
            "custom_monthly_fee": 3000,
            "students": [legacy_student],
        }
        queued = []

        def fake_start(items):
            queued.extend(items)
            return True

        with patch.object(app, "PASSWORD_ENC_KEY", key), \
             patch.object(app, "load_push_subscriptions", return_value=[]), \
             patch.object(app, "load_parent_activity", return_value={}), \
             patch.object(app.requests, "get", return_value=response([legacy_family])), \
             patch.object(app, "_migrate_password_record", side_effect=AssertionError("GET /api/families must not migrate synchronously")), \
             patch.object(app, "_start_background_password_migration", side_effect=fake_start):
            res = self.client.get("/api/families")

        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["password"], "K7M4-P9X2")
        self.assertEqual([(tbl, row["id"]) for tbl, row in queued], [("families", "fam-bg-1"), ("students", "stu-bg-1")])

    def test_push_reliability_24h_ttl_no_split_brain_and_sw_dual_role_renewal(self):
        sub_info = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": dict(VALID_PUSH_KEYS)}
        with patch.object(app, "webpush") as mock_webpush, \
             patch.object(app, "VAPID_PRIVATE_KEY", "priv-key"), \
             patch.object(app, "VAPID_EMAIL", "mailto:test@example.com"):
            status, endpoint, err = app._deliver_single_push(sub_info, '{"title":"Test"}')
        self.assertEqual(status, "sent")
        self.assertEqual(endpoint, sub_info["endpoint"])
        self.assertIsNone(err)
        self.assertEqual(mock_webpush.call_args.kwargs.get("ttl"), 86400)

        with patch.object(app, "_push_table_available", return_value=True), \
             patch.object(app, "_sb_post", return_value=response({"error": "db down"}, ok=False, status_code=500)) as post_mock, \
             patch.object(app, "supabase_kv_set", side_effect=AssertionError("Must not downgrade to legacy KV when table is available")):
            saved = app.upsert_push_subscription("fam-split-check", sub_info)
        self.assertFalse(saved)
        self.assertEqual(post_mock.call_count, 2)

        sw_text = (Path(__file__).resolve().parent / "static" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("pushsubscriptionchange", sw_text)
        sw_renewal = sw_text.split("pushsubscriptionchange", 1)[1]
        self.assertIn("/api/parent/push/public-key", sw_renewal)
        self.assertIn("/api/parent/push/subscribe", sw_renewal)
        self.assertIn("/api/teacher/push/subscribe", sw_renewal)

        parent_html = (Path(__file__).resolve().parent / "templates" / "parent_portal.html").read_text(encoding="utf-8")
        self.assertNotIn("/api/parent/push/test-self", parent_html)


if __name__ == "__main__":
    unittest.main()
