"""Parent and teacher notification checks, one alert type per test.

All data here is fake (fam-a, fam-b, fam-c, push.example endpoints). Phone
delivery is replaced by a mock of webpush, so these tests prove which devices
the server tries to reach and what lands in the in-app inbox. They cannot
prove that a real Android phone showed the alert in its notification bar.
"""
import json
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import app


def response(payload, ok=True, status_code=200):
    return Mock(ok=ok, status_code=status_code, json=lambda: payload, text=json.dumps(payload))


KEYS = {
    "p256dh": base64.urlsafe_b64encode(b"\x04" + b"\x01" * 64).rstrip(b"=").decode("ascii"),
    "auth": base64.urlsafe_b64encode(b"\x02" * 16).rstrip(b"=").decode("ascii"),
}


def sub(family_id, n):
    return {"family_id": family_id, "subscription": {"endpoint": f"https://push.example/{n}", "keys": dict(KEYS)}}


def pushed_endpoints(mock_push):
    return sorted(call.kwargs["subscription_info"]["endpoint"] for call in mock_push.call_args_list)


def pushed_payloads(mock_push):
    return [json.loads(call.kwargs["data"]) for call in mock_push.call_args_list]


class NotificationTests(unittest.TestCase):
    def setUp(self):
        app.app.config["TESTING"] = True
        self.client = app.app.test_client()
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patchers = [
            patch.object(app, "NOTIF_HISTORY_FILE", str(d / "hist.json")),
            patch.object(app, "PUSH_SUBS_FILE", str(d / "subs.json")),
            patch.object(app, "TEACHER_PUSH_SUBS_FILE", str(d / "tsubs.json")),
            patch.object(app, "SUNDAY_SCHEDULE_FILE", str(d / "sunday.json")),
            patch.object(app, "FEE_REMINDER_LOG_FILE", str(d / "feelog.json")),
            patch.object(app, "FEE_STORE_FILE", str(d / "store.json")),
            patch.object(app, "VAPID_PUBLIC_KEY", "pub-test"),
            patch.object(app, "VAPID_PRIVATE_KEY", "priv-test"),
        ]
        for p in self.patchers:
            p.start()
        # Two families with phones saved, a third without any phone.
        app.save_push_subscriptions([sub("fam-a", 1), sub("fam-a", 2), sub("fam-b", 3)])

    def tearDown(self):
        for p in self.patchers:
            p.stop()
        app.app.config.pop("TEST_ATTENDANCE_PUSH", None)
        self.tmp.cleanup()

    def history(self, family_id):
        return [h for h in app.load_notif_history() if h["family_id"] == family_id]

    # 1. Single parent: only that family's phones are reached, inbox gets one entry.
    def test_single_parent_fee_reminder_reaches_only_that_family(self):
        def fake_get(url, headers=None, params=None, **_):
            if url.endswith("/families"):
                return response([
                    {"id": "fam-a", "guardian_name": "Test A", "custom_monthly_fee": 4000, "custom_due_day": 10},
                    {"id": "fam-b", "guardian_name": "Test B", "custom_monthly_fee": 4000, "custom_due_day": 10},
                ])
            if url.endswith("/fee_invoices"):
                return response([])
            raise AssertionError(url)

        with patch.object(app.requests, "get", side_effect=fake_get), patch.object(app, "webpush") as push:
            res = self.client.post("/api/fees/send-reminder", json={"family_id": "fam-a"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["sent"], 2)
        self.assertEqual(pushed_endpoints(push), ["https://push.example/1", "https://push.example/2"])
        self.assertEqual([h["kind"] for h in self.history("fam-a")], ["fee"])
        self.assertEqual(self.history("fam-b"), [])

    def test_admin_single_parent_test_push_reports_no_phone_for_unsubscribed_family(self):
        with self.client.session_transaction() as s:
            s["role"] = "admin"
        with patch.object(app, "webpush") as push:
            ok = self.client.post("/api/admin/parent-push/test", json={"family_id": "fam-b"})
            none = self.client.post("/api/admin/parent-push/test", json={"family_id": "fam-c"})
        self.assertEqual(ok.get_json()["sent"], 1)
        self.assertEqual(none.get_json()["no_subscription"], 1)
        self.assertEqual(pushed_endpoints(push), ["https://push.example/3"])
        # A test alert is not saved in the parent's inbox.
        self.assertEqual(self.history("fam-b"), [])

    # 2. Bulk: an announcement to all reaches every saved phone once and shows in-app.
    def test_bulk_announcement_reaches_every_subscribed_phone_and_shows_in_app(self):
        created = response([{"id": "ann-1", "title": "Holiday", "message": "Closed tomorrow", "target_class": "ALL"}], status_code=201)
        with patch.object(app.requests, "post", return_value=created), patch.object(app, "webpush") as push:
            res = self.client.post("/api/announcements", json={"title": "Holiday", "message": "Closed tomorrow", "target_class": "ALL"})
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.get_json()["push_sent"], 3)
        self.assertEqual(len(push.call_args_list), 3)
        self.assertTrue(all(p["tag"] == "ann-ann-1" for p in pushed_payloads(push)))

        # In-app: the announcement is read straight from the announcements table.
        def fake_get(url, headers=None, params=None, **_):
            if "/students" in url:
                return response([{"id": "s1", "name": "Kid A", "class_level": "Class 9"}])
            if "/announcements" in url:
                return response([{"id": "ann-1", "title": "Holiday", "message": "Closed tomorrow",
                                  "target_class": "ALL", "created_at": "2026-12-15T05:00:00+00:00"}])
            if "/attendance" in url:
                return response([])
            return response([])
        with patch.object(app.requests, "get", side_effect=fake_get):
            inbox = self.client.get("/api/parent/notifications?family_id=fam-c").get_json()["notifications"]
        self.assertIn("Holiday", [n["title"] for n in inbox])

    # 3. Absence: only the absent student's family is alerted, once.
    def test_absence_alert_goes_to_that_family_only(self):
        app.app.config["TEST_ATTENDANCE_PUSH"] = True
        today = app.pkt_today().isoformat()

        def fake_get(url, headers=None, params=None, **_):
            if url.endswith("/attendance"):
                return response([])  # nothing published yet today
            if url.endswith("/students"):
                return response([{"id": "stu-b", "family_id": "fam-b", "name": "Kid B", "class_level": "Class 9"}])
            raise AssertionError(url)

        with patch.object(app.requests, "get", side_effect=fake_get), \
             patch.object(app.requests, "post", return_value=response([{"student_id": "stu-b"}])), \
             patch.object(app, "_schedule_or_clear_partial_attendance_ping"), \
             patch.object(app, "webpush") as push:
            res = self.client.post(f"/api/attendance?date={today}", json={
                "records": [{"student_id": "stu-b", "status": "ABSENT"}], "marked_by": "Test Teacher",
            })
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(pushed_endpoints(push), ["https://push.example/3"])
        self.assertIn("Absent", pushed_payloads(push)[0]["title"])
        self.assertEqual([h["kind"] for h in self.history("fam-b")], ["absent"])
        self.assertEqual(self.history("fam-a"), [])

    # 4. Teacher alerts go to teacher phones only, never to parents.
    def test_teacher_alerts_reach_teacher_phones_not_parents(self):
        app.save_teacher_push_subscriptions([
            {"teacher_name": "Test Teacher", "subscription": {"endpoint": "https://push.example/t1", "keys": dict(KEYS)}},
            {"teacher_name": "Other Teacher", "subscription": {"endpoint": "https://push.example/t2", "keys": dict(KEYS)}},
        ])
        with patch.object(app, "webpush") as push:
            all_res = app.send_push_to_all_teachers("Attendance reminder", "Please mark attendance", record_history=False)
        self.assertEqual(all_res["sent"], 2)
        self.assertEqual(pushed_endpoints(push), ["https://push.example/t1", "https://push.example/t2"])
        self.assertTrue(all(p["url"] == "/teacher" for p in pushed_payloads(push)))

        with patch.object(app, "webpush") as push:
            one = app.send_push_to_teacher("Test Teacher", "Save attendance", "You have unsaved attendance")
        self.assertEqual(one["sent"], 1)
        self.assertEqual(pushed_endpoints(push), ["https://push.example/t1"])
        self.assertEqual(app.load_notif_history(), [])

    # 5. Sunday class notice: phone alert sent, inbox shows it once (was twice).
    def test_sunday_class_notice_is_not_duplicated_in_inbox(self):
        app.app.config["TESTING"] = False
        try:
            with self.client.session_transaction() as s:
                s["role"] = "admin"
            students = Mock(ok=True, status_code=200, json=lambda: [
                {"family_id": "fam-a", "class_level": "Class 9"},
                {"family_id": "fam-c", "class_level": "Class 9"},
            ])
            with patch.object(app, "SUPABASE_URL", "https://example.supabase.co"), \
                 patch.object(app, "SUPABASE_KEY", "test-key"), \
                 patch.object(app._http_session, "get", return_value=students), \
                 patch.object(app, "_parent_auth_enforced", return_value=False), \
                 patch.object(app, "webpush") as push:
                res = self.client.post("/api/sunday-schedule", json={
                    "date": "2026-12-20", "classes": ["Class 9"], "notify_parents": True,
                })
        finally:
            app.app.config["TESTING"] = True
        self.assertEqual(res.status_code, 201, res.get_data(as_text=True))
        self.assertEqual(res.get_json()["notified_families"], 2)
        self.assertEqual(pushed_endpoints(push), ["https://push.example/1", "https://push.example/2"])
        self.assertEqual(len(self.history("fam-a")), 1)
        self.assertEqual(self.history("fam-a")[0]["kind"], "announcement")
        # Family without a phone still sees it in the app.
        self.assertEqual(len(self.history("fam-c")), 1)

    # 6. In-app entry is kept even when phone push is not configured.
    def test_inbox_entry_is_saved_even_without_phone_push(self):
        with patch.object(app, "VAPID_PRIVATE_KEY", ""), patch.object(app, "webpush") as push:
            res = app.send_push_to_family("fam-a", "Test Result", "Kid A scored 18/20", tag="quiz-q1-s1")
        self.assertEqual(push.call_count, 0)
        self.assertEqual(res["sent"], 0)
        self.assertEqual([h["kind"] for h in self.history("fam-a")], ["quiz"])

    def test_portal_and_service_worker_wiring(self):
        root = Path(__file__).resolve().parent
        html = (root / "templates" / "parent_portal.html").read_text(encoding="utf-8")
        sw = (root / "static" / "sw.js").read_text(encoding="utf-8")
        # Device status is shown to the parent.
        self.assertIn('id="push-status-on"', html)
        self.assertIn('id="notif-modal-push-status"', html)
        # Permission popup only from the Turn on button, never on page load.
        self.assertEqual(html.count("Notification.requestPermission("), 1)
        # Re-check when the parent changes the permission in settings.
        self.assertIn("Notification.permission !== lastParentPushPermission", html)
        # Open portal refreshes the bell when a phone alert arrives.
        self.assertIn('"PUSH_RECEIVED"', sw)
        self.assertIn('"PUSH_RECEIVED"', html)
        self.assertIn("showNotification", sw)

    def _auto_reminders(self, families, invoices):
        def fake_get(url, **kwargs):
            return response(invoices if "fee_invoices" in url else families)
        sent = []
        def fake_push(family_id, title, body, **kwargs):
            sent.append((family_id, body))
            return {"sent": 1, "failed": 0, "no_subscription": 0}
        with patch.object(app, "_sb_get", side_effect=fake_get), \
             patch.object(app, "webpush", object()), \
             patch.object(app, "VAPID_PUBLIC_KEY", "pub"), patch.object(app, "VAPID_PRIVATE_KEY", "priv"), \
             patch.object(app, "SUPABASE_URL", "https://fake.invalid"), patch.object(app, "SUPABASE_KEY", "key"), \
             patch.object(app, "send_push_to_family", side_effect=fake_push), \
             patch.object(app, "load_reminder_log", return_value={}), patch.object(app, "save_reminder_log"), \
             patch.object(app, "load_push_subscriptions", return_value=[]), \
             patch.object(app, "supabase_kv_get", return_value=None):
            app.run_due_date_auto_reminders()
        return sent

    def test_auto_reminder_skips_family_whose_children_all_paid(self):
        families = [{"id": "fam-kids", "custom_monthly_fee": 0, "custom_due_day": 1,
                     "students": [{"id": "k1", "custom_monthly_fee": 2500, "is_active": True},
                                  {"id": "k2", "custom_monthly_fee": 2200, "is_active": True},
                                  {"id": "k3", "custom_monthly_fee": 1800, "is_active": False}]}]
        paid = [{"family_id": "fam-kids", "student_id": "k1", "status": "PAID"},
                {"family_id": "fam-kids", "student_id": "k2", "status": "PAID"}]
        self.assertEqual(self._auto_reminders(families, paid), [])

    def test_auto_reminder_asks_only_for_the_unpaid_child(self):
        families = [{"id": "fam-kids", "custom_monthly_fee": 0, "custom_due_day": 1,
                     "students": [{"id": "k1", "custom_monthly_fee": 2500, "is_active": True},
                                  {"id": "k2", "custom_monthly_fee": 2200, "is_active": True}]}]
        sent = self._auto_reminders(families, [{"family_id": "fam-kids", "student_id": "k1", "status": "PAID"}])
        self.assertEqual(len(sent), 1)
        self.assertIn("Rs. 2,200", sent[0][1])

    def test_auto_reminder_family_fee_paid_or_unpaid_unchanged(self):
        families = [{"id": "fam-paid", "custom_monthly_fee": 3000, "custom_due_day": 1, "students": []},
                    {"id": "fam-due", "custom_monthly_fee": 4500, "custom_due_day": 1, "students": []}]
        sent = self._auto_reminders(families, [{"family_id": "fam-paid", "student_id": None, "status": "PAID"}])
        self.assertEqual([family for family, _ in sent], ["fam-due"])
        self.assertIn("Rs. 4,500", sent[0][1])

    def test_parent_style_file_version_matches_service_worker(self):
        sw = (Path(app.__file__).parent / "static" / "sw.js").read_text(encoding="utf-8")
        self.assertIn(f'STATIC_ASSET_VERSION = "{app.STATIC_ASSET_VERSION}"', sw)
        self.assertNotEqual(app.STATIC_ASSET_VERSION, "20261208-parent-1")


if __name__ == "__main__":
    unittest.main()
