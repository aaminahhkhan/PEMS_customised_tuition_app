"""Checks for the fixes from the Dec 15 whole-app audit. Fake data only: no network,
temporary store files, phone pushes replaced by a recorder."""
import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch


def response(payload, ok=True, status_code=200):
    return Mock(ok=ok, status_code=status_code, json=lambda: payload, text=json.dumps(payload))


class AuditFixTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "NOTIF_HISTORY_FILE", str(directory / "hist.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2027, 1, 5)))
        self.client = app.app.test_client()
        self.pushes = []
        self.enterContext(patch.object(app, "send_push_to_family", side_effect=self._record_push))

    def _record_push(self, family_id, title, body, *args, **kwargs):
        self.pushes.append((family_id, title, body))
        return {"sent": 1, "failed": 0, "no_subscription": 0}

    # ---- B1: "Next month's subjects" card ----
    def _portal_students(self, **options):
        if options:
            self.app._fee_store_set("parent_enrollment_options", options)
        family = {"id": "fam-a", "custom_monthly_fee": 3000, "custom_due_day": 10, "students": [
            {"id": "s9", "name": "Ali", "class_level": "Class 9", "is_active": True,
             "subjects_mode": "ALL", "selected_subjects": []},
            {"id": "s10", "name": "Sara", "class_level": "Class 10", "is_active": True,
             "subjects_mode": "SPECIFIC", "selected_subjects": ["Maths", "Physics", "Computer"]},
            {"id": "s8", "name": "Omar", "class_level": "Class 8", "is_active": True},
        ]}
        with patch.object(self.app, "_sb_get", return_value=response([])), \
             patch.object(self.app, "get_cached_academy_settings", return_value=({}, True)), \
             patch.object(self.app, "load_payment_methods", return_value=[]):
            payload, _ = self.app._build_parent_portal_payload(family, {})
        return {student["id"]: student for student in payload["students"]}

    def test_subjects_card_hidden_when_subject_changes_are_off(self):
        students = self._portal_students()
        self.assertTrue(all("next_month_subjects" not in s for s in students.values()))
        students = self._portal_students(subject_changes=False, test_applications=True, show_packages=True)
        self.assertTrue(all("next_month_subjects" not in s for s in students.values()))

    def test_subjects_card_shows_real_subjects_when_switched_on(self):
        students = self._portal_students(subject_changes=True)
        # Subjects not set: never list the whole class (Computer AND Biology).
        self.assertEqual(students["s9"]["next_month_subjects"], [])
        self.assertEqual(students["s10"]["next_month_subjects"], ["Maths", "Physics", "Computer"])
        self.assertNotIn("next_month_subjects", students["s8"])

    def test_subjects_card_still_shows_an_existing_request_when_switched_off(self):
        self.app._fee_store_set("parent_enrollment_requests", {
            "s10:2027-02": {"student_id": "s10", "family_id": "fam-a", "month": "2027-02",
                            "status": "PENDING", "subjects": ["Maths"]}})
        students = self._portal_students()
        self.assertIn("next_month_subjects", students["s10"])
        self.assertNotIn("next_month_subjects", students["s9"])

    # ---- S1: no "fee due" reminder while a payment waits for approval ----
    def _families(self):
        return [{"id": "fam-a", "custom_monthly_fee": 3000, "custom_due_day": 1, "students": []},
                {"id": "fam-b", "custom_monthly_fee": 4000, "custom_due_day": 1, "students": []},
                {"id": "fam-c", "custom_monthly_fee": 2500, "custom_due_day": 1, "students": []}]

    def _store_combined(self, family_id, tuition, status="PENDING", month="January 2027"):
        payments = self.app._combined_payments()
        payments[f"pay-{family_id}"] = {"id": f"pay-{family_id}", "family_id": family_id, "month": month,
                                        "tuition": tuition, "status": status, "charges": [],
                                        "transaction_ref": f"T{family_id}", "created_at": "2027-01-05T10:00:00"}
        self.app._fee_store_set("combined_online_payments", payments)

    def _fake_get(self, invoices):
        def fake_get(url, **kwargs):
            return response(self._families() if url.endswith("/families") else invoices)
        return fake_get

    def _auto(self, invoices):
        with patch.object(self.app, "_sb_get", side_effect=self._fake_get(invoices)), \
             patch.object(self.app, "webpush", object()), \
             patch.object(self.app, "VAPID_PUBLIC_KEY", "pub"), patch.object(self.app, "VAPID_PRIVATE_KEY", "priv"), \
             patch.object(self.app, "SUPABASE_URL", "https://fake.invalid"), patch.object(self.app, "SUPABASE_KEY", "key"), \
             patch.object(self.app, "load_reminder_log", return_value={}), patch.object(self.app, "save_reminder_log"), \
             patch.object(self.app, "load_push_subscriptions", return_value=[]):
            self.app.run_due_date_auto_reminders()
        return sorted(family for family, _, _ in self.pushes)

    def test_auto_reminder_skips_pending_combined_and_pending_online_payment(self):
        self._store_combined("fam-a", tuition=3000)
        invoices = [{"family_id": "fam-b", "student_id": None, "status": "VERIFICATION_PENDING"}]
        self.assertEqual(self._auto(invoices), ["fam-c"])

    def test_test_only_or_old_combined_payment_does_not_stop_tuition_reminder(self):
        self._store_combined("fam-a", tuition=0)
        self._store_combined("fam-b", tuition=4000, month="December 2026")
        self._store_combined("fam-c", tuition=2500, status="REJECTED")
        self.assertEqual(self._auto([]), ["fam-a", "fam-b", "fam-c"])

    def test_bulk_and_single_reminder_skip_payment_waiting_for_approval(self):
        self._store_combined("fam-a", tuition=3000)
        invoices = [{"family_id": "fam-b", "student_id": None, "status": "VERIFICATION_PENDING"}]
        from datetime import datetime
        with patch.object(self.app, "_sb_get", side_effect=self._fake_get(invoices)), \
             patch.object(self.app, "pkt_now", return_value=datetime(2027, 1, 5, 10, 0)), \
             patch.object(self.app, "load_push_subscriptions", return_value=[]):
            bulk = self.client.post("/api/fees/send-reminder", json={"send_all": True})
            single = self.client.post("/api/fees/send-reminder", json={"family_id": "fam-a"})
            # fam-c was just reminded by the bulk send, so a second one today needs the admin's confirmation.
            other_unconfirmed = self.client.post("/api/fees/send-reminder", json={"family_id": "fam-c"})
            other = self.client.post("/api/fees/send-reminder", json={"family_id": "fam-c", "resend_confirmed": True})
        self.assertEqual(bulk.get_json()["targets"], 1)
        self.assertEqual(single.status_code, 409)
        self.assertEqual(other_unconfirmed.status_code, 409)
        self.assertTrue(other_unconfirmed.get_json()["already_notified_today"])
        self.assertEqual(other.status_code, 200)
        self.assertEqual([family for family, _, _ in self.pushes], ["fam-c", "fam-c"])

    # ---- S2: parent portal saved data in one read ----
    def test_prefetch_loads_all_keys_in_one_read_and_fills_cache(self):
        calls = []

        def fake_get(url, **kwargs):
            calls.append(kwargs["params"])
            return response([
                {"id": 1, "title": "student_pricing", "message": json.dumps({"s1": {"type": "TUITION"}})},
                {"id": 2, "title": "test_fees", "message": json.dumps([{"id": "t1"}])},
                {"id": 3, "title": "test_fees", "message": json.dumps([{"id": "newer-duplicate"}])},
            ])

        cache = {}
        with patch.dict(self.app.app.config, {"TESTING": False}), \
             patch.object(self.app, "_supabase_kv_enabled", return_value=True), \
             patch.object(self.app, "_cache_get", side_effect=lambda key: cache.get(key)), \
             patch.object(self.app, "_cache_set", side_effect=lambda key, value, ttl_seconds=60: cache.__setitem__(key, value)), \
             patch.object(self.app, "_sb_get", side_effect=fake_get):
            self.app.supabase_kv_prefetch(self.app.PARENT_PORTAL_KV_KEYS)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]["title"].startswith("in.("))
            # Every key now comes from the cache: no further reads.
            self.assertEqual(self.app.supabase_kv_get("student_pricing"), {"s1": {"type": "TUITION"}})
            self.assertEqual(self.app.supabase_kv_get("test_fees"), [{"id": "t1"}])
            self.assertIsNone(self.app.supabase_kv_get("fee_plan"))
            self.assertEqual(len(calls), 1)

    def test_prefetch_failure_caches_nothing_so_save_guard_still_works(self):
        cache = {}
        with patch.dict(self.app.app.config, {"TESTING": False}), \
             patch.object(self.app, "_supabase_kv_enabled", return_value=True), \
             patch.object(self.app, "_cache_get", side_effect=lambda key: cache.get(key)), \
             patch.object(self.app, "_cache_set", side_effect=lambda key, value, ttl_seconds=60: cache.__setitem__(key, value)), \
             patch.object(self.app, "_sb_get", return_value=response({"message": "boom"}, ok=False, status_code=500)):
            self.app.supabase_kv_prefetch(self.app.PARENT_PORTAL_KV_KEYS)
        self.assertEqual(cache, {})

    # ---- S3: deleting a session with approved unpaid fees ----
    def _session_with_fees(self):
        self.app._fee_store_set("test_sessions", [{"id": "sess1", "title": "Mock", "classes": ["Class 10"]}])
        self.app._fee_store_set("test_fees", [
            {"id": "f1", "session_id": "sess1", "family_id": "fam-a", "amount": 1500, "status": "PENDING", "title": "Mock"},
            {"id": "f2", "session_id": "sess1", "family_id": "fam-b", "amount": 1350, "status": "PAID", "title": "Mock"},
        ])

    def test_delete_session_asks_before_removing_unpaid_fees(self):
        self._session_with_fees()
        first = self.client.delete("/api/test-sessions/sess1")
        self.assertEqual(first.status_code, 409)
        body = first.get_json()
        self.assertEqual((body["needs_confirm"], body["unpaid_fees"], body["families"], body["total"]), (True, 1, 1, 1500))
        self.assertEqual(len(self.app.load_test_sessions()), 1)
        self.assertEqual(len(self.app.load_test_fees()), 2)

        confirmed = self.client.delete("/api/test-sessions/sess1?remove_unpaid=1&notify=1")
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(self.app.load_test_sessions(), [])
        self.assertEqual([fee["id"] for fee in self.app.load_test_fees()], ["f2"])
        self.assertEqual(len(self.pushes), 1)
        family, title, text = self.pushes[0]
        self.assertEqual((family, title), ("fam-a", "Test fee removed"))
        self.assertIn("Rs. 1,500", text)

    def test_delete_session_without_notify_sends_nothing_and_no_unpaid_needs_no_confirm(self):
        self._session_with_fees()
        self.assertEqual(self.client.delete("/api/test-sessions/sess1?remove_unpaid=1").status_code, 200)
        self.assertEqual(self.pushes, [])
        self.app._fee_store_set("test_sessions", [{"id": "sess2", "title": "Empty"}])
        self.assertEqual(self.client.delete("/api/test-sessions/sess2").status_code, 200)

    # ---- S4: one-off fee due date ----
    def _new_fee(self, due_date):
        student = {"id": "s9", "name": "Ali", "family_id": "fam-a", "class_level": "Class 10", "is_active": True,
                   "families": {"id": "fam-a", "guardian_name": "Khan"}}
        with patch.object(self.app, "_fetch_student_with_family", return_value=student), \
             patch.object(self.app, "_sb_get", return_value=response([{"id": "fam-a", "guardian_name": "Khan"}])):
            return self.client.post("/api/test-fees", json={"student_id": "s9", "title": "Trip", "amount": 300,
                                                            "billing_month": "2027-01", "due_date": due_date})

    def test_one_off_fee_refuses_past_due_date(self):
        response_past = self._new_fee("2026-01-01")
        self.assertEqual(response_past.status_code, 400)
        self.assertIn("past", response_past.get_json()["error"])
        self.assertEqual(self.app.load_test_fees(), [])

    def test_one_off_fee_alert_shows_the_year(self):
        created = self._new_fee("2027-01-15")
        self.assertEqual(created.status_code, 201, created.get_json())
        self.assertIn("due 15 Jan 2027", self.pushes[0][2])
        fee_id = created.get_json()["id"]
        self.assertEqual(self.client.patch(f"/api/test-fees/{fee_id}", json={"due_date": "2027-01-01"}).status_code, 400)
        self.assertEqual(self.client.patch(f"/api/test-fees/{fee_id}", json={"due_date": "2027-01-20"}).status_code, 200)

    # ---- Deactivation: fees, reminders, stats ----
    def _fee_ledger(self, families, invoices=()):
        def fake_get(url, **kwargs):
            if "academy_settings" in url:
                return response([{"online_extra_fee": 100}])
            if "fee_invoices" in url:
                return response(list(invoices))
            return response(families)
        with patch.object(self.app, "_sb_get", side_effect=fake_get), \
             patch.object(self.app, "pkt_now", return_value=__import__("datetime").datetime(2027, 1, 5, 10, 0)):
            return self.client.get("/api/fees").get_json()

    def _deactivation_families(self):
        kid = lambda sid, active=True: {"id": sid, "name": sid, "class_level": "Class 9",
                                         "custom_monthly_fee": 1500, "is_active": active}
        base = {"guardian_phone": "0300", "custom_due_day": 10, "custom_monthly_fee": 3000}
        return [
            {**base, "id": "ok", "guardian_name": "Active", "is_active": True, "students": [kid("a1"), kid("a2")]},
            {**base, "id": "half", "guardian_name": "OneLeft", "is_active": True, "students": [kid("h1"), kid("h2", False)]},
            {**base, "id": "off", "guardian_name": "FamilyOff", "is_active": False, "students": [kid("o1", False), kid("o2", False)]},
            {**base, "id": "allkids", "guardian_name": "KidsOff", "is_active": True, "students": [kid("k1", False)]},
            {**base, "id": "paidoff", "guardian_name": "PaidThenOff", "is_active": False, "students": [kid("p1", False)]},
            {**base, "id": "nokids", "guardian_name": "NoKids", "is_active": True, "students": []},
        ]

    def test_fee_ledger_leaves_out_deactivated_families(self):
        paid = {"family_id": "paidoff", "student_id": None, "month_year": "January 2027", "status": "PAID"}
        ledger = self._fee_ledger(self._deactivation_families(), [paid])
        shown = {row["family_id"]: row for row in ledger["fees"]}
        self.assertEqual(sorted(shown), ["half", "nokids", "ok", "paidoff"])
        self.assertEqual(shown["half"]["kids"], ["h1 (Class 9)"])
        self.assertFalse(shown["ok"]["inactive"])
        # A payment already received stays listed, labelled inactive, so totals add up.
        self.assertTrue(shown["paidoff"]["inactive"])
        self.assertEqual(shown["paidoff"]["status"], "PAID")

    def test_reminders_skip_deactivated_families(self):
        families = self._families()
        families[0]["students"] = [{"id": "x1", "custom_monthly_fee": 3000, "is_active": False}]
        families[1]["is_active"] = False
        with patch.object(self.app, "_sb_get", side_effect=self._fake_get([])), \
             patch.object(self.app, "pkt_now", return_value=__import__("datetime").datetime(2027, 1, 5, 10, 0)), \
             patch.object(self.app, "load_push_subscriptions", return_value=[]):
            self._families = lambda: families
            bulk = self.client.post("/api/fees/send-reminder", json={"send_all": True})
            single = self.client.post("/api/fees/send-reminder", json={"family_id": "fam-a"})
        self.assertEqual(bulk.get_json()["targets"], 1)
        self.assertEqual(single.status_code, 409)
        self.pushes.clear()
        # The automatic run skips families reminded by hand today; clear that log to check deactivation alone.
        self.app._fee_store_set("fee_notify_log", {})
        self.assertEqual(self._auto([]), ["fam-c"])

    def test_stats_count_only_active_families(self):
        def fake_fetch(table, params=None):
            if table == "students":
                return [{"id": "s1", "is_active": True}, {"id": "s2", "is_active": False}], None
            if table == "families":
                return [{"id": "f1", "is_active": True}, {"id": "f2", "is_active": False}, {"id": "f3"}], None
            return [], None
        with patch.object(self.app, "fetch_all", side_effect=fake_fetch), \
             patch.object(self.app, "get_cached_academy_settings", return_value=({}, True)):
            stats = self.client.get("/api/stats").get_json()
        self.assertEqual((stats["total_students"], stats["total_families"]), (1, 2))


if __name__ == "__main__":
    unittest.main()
