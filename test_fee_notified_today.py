"""Admin sees which families were sent a fee reminder today, and is warned before reminding them again.
Fake data only: no network, temporary store files, phone pushes replaced by a recorder."""
import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch


def response(payload, ok=True, status_code=200):
    return Mock(ok=ok, status_code=status_code, json=lambda: payload, text=json.dumps(payload))


class FeeNotifiedTodayTests(unittest.TestCase):
    TODAY = date(2027, 1, 5)

    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "NOTIF_HISTORY_FILE", str(directory / "hist.json")))
        self.enterContext(patch.object(app, "supabase_kv_get", return_value=None))
        self.enterContext(patch.object(app, "_supabase_kv_enabled", return_value=False))
        self.today = self.TODAY
        self.now = datetime(2027, 1, 5, 10, 5, tzinfo=app.PKT_TZ)
        self.enterContext(patch.object(app, "pkt_today", side_effect=lambda: self.today))
        self.enterContext(patch.object(app, "pkt_now", side_effect=lambda: self.now))
        self.enterContext(patch.object(app, "OVERDUE_MODE_ENABLED", True))
        self.client = app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["role"] = "admin"
        self.pushes = []
        self.reminder_log = {}
        # Test Family A has a phone registered, Test Family B has none, Test Family C's push fails.
        self.push_result = {"fam-a": {"sent": 1, "failed": 0, "no_subscription": 0},
                            "fam-b": {"sent": 0, "failed": 0, "no_subscription": 1},
                            "fam-c": {"sent": 0, "failed": 1, "no_subscription": 0}}
        self.enterContext(patch.object(app, "send_push_to_family", side_effect=self._push))
        self.families = [
            {"id": "fam-a", "guardian_name": "Test Family A", "custom_monthly_fee": 3000, "custom_due_day": 1, "students": []},
            {"id": "fam-b", "guardian_name": "Test Family B", "custom_monthly_fee": 3000, "custom_due_day": 8, "students": []},
            {"id": "fam-c", "guardian_name": "Test Family C", "custom_monthly_fee": 3000, "custom_due_day": 1, "students": []},
            {"id": "fam-paid", "guardian_name": "Test Family Paid", "custom_monthly_fee": 3000, "custom_due_day": 1, "students": []},
        ]
        self.invoices = [{"family_id": "fam-paid", "student_id": None, "month_year": "January 2027", "status": "PAID"}]

    def _push(self, family_id, title, body, *args, **kwargs):
        self.pushes.append((family_id, title))
        return dict(self.push_result.get(family_id, {"sent": 1, "failed": 0, "no_subscription": 0}))

    def _fake_get(self, url, **kwargs):
        return response(self.families if url.endswith("/families") else self.invoices)

    def _auto(self):
        self.pushes.clear()
        with patch.object(self.app, "_sb_get", side_effect=self._fake_get), \
             patch.object(self.app, "webpush", object()), \
             patch.object(self.app, "VAPID_PUBLIC_KEY", "pub"), patch.object(self.app, "VAPID_PRIVATE_KEY", "priv"), \
             patch.object(self.app, "SUPABASE_URL", "https://fake.invalid"), patch.object(self.app, "SUPABASE_KEY", "key"), \
             patch.object(self.app, "load_reminder_log", side_effect=lambda: dict(self.reminder_log)), \
             patch.object(self.app, "save_reminder_log", side_effect=lambda data: self.reminder_log.update(data)), \
             patch.object(self.app, "load_push_subscriptions", return_value=[]):
            return self.app.run_due_date_auto_reminders(self.today)

    def _manual(self, **body):
        self.pushes.clear()
        with patch.object(self.app, "_sb_get", side_effect=self._fake_get), \
             patch.object(self.app, "load_push_subscriptions", return_value=[]):
            return self.client.post("/api/fees/send-reminder", json=body)

    def _today(self):
        return self.client.get("/api/fees/notified-today").get_json()

    # ---- the list and summary ----
    def test_nothing_sent_yet_shows_an_empty_summary(self):
        data = self._today()
        self.assertEqual(data["date"], "2027-01-05")
        self.assertEqual(data["families"], {})
        self.assertEqual(data["summary"]["families"], 0)

    def test_automatic_reminders_are_listed_with_time_type_and_phone_status(self):
        self._auto()
        data = self._today()
        self.assertEqual(sorted(data["families"]), ["fam-a", "fam-b", "fam-c"])
        a = data["families"]["fam-a"][0]
        self.assertEqual((a["source"], a["what"], a["kind"], a["phone"]), ("auto", "tuition", "overdue", "sent"))
        self.assertEqual(a["at"], "2027-01-05T10:05:00+05:00")
        self.assertEqual(a["guardian_name"], "Test Family A")
        b = data["families"]["fam-b"][0]
        self.assertEqual((b["kind"], b["phone"]), ("reminder", "no_device"))   # due on the 8th: gentle reminder
        self.assertEqual(data["families"]["fam-c"][0]["phone"], "failed")
        self.assertEqual(data["summary"], {"families": 3, "reminders": 3, "auto": 3, "manual": 0, "phone": 1, "in_app_only": 2})

    def test_manual_reminder_is_listed_as_sent_by_admin(self):
        self.assertEqual(self._manual(family_id="fam-a").status_code, 200)
        entry = self._today()["families"]["fam-a"][0]
        self.assertEqual((entry["source"], entry["phone"], entry["devices"]), ("manual", "sent", 1))

    def test_test_and_one_off_fee_reminders_are_listed_too(self):
        fees = [{"id": "f1", "family_id": "fam-paid", "student_name": "Test Child", "title": "Test fee",
                 "amount": 500, "status": "PENDING", "due_date": "2027-01-06", "billing_month": "2027-01"}]
        self.app._fee_store_set("test_fees", fees)
        self._auto()
        entry = self._today()["families"]["fam-paid"][0]
        self.assertEqual((entry["source"], entry["what"]), ("auto", "extra"))

    def test_only_todays_reminders_show_and_the_log_keeps_a_week(self):
        self._manual(family_id="fam-a")
        self.today = self.TODAY + timedelta(days=1)
        self.assertEqual(self._today()["families"], {})
        for offset in range(2, 10):
            self.today = self.TODAY + timedelta(days=offset)
            self.app.record_fee_notifications([{"family_id": "fam-a", "at": "x"}], self.today)
        self.assertEqual(len(self.app.load_fee_notify_log()), 7)
        self.assertNotIn("2027-01-05", self.app.load_fee_notify_log())

    def test_list_is_admin_only(self):
        with patch.object(self.app, "_auth_enabled", return_value=True):
            with self.client.session_transaction() as sess:
                sess["role"] = "teacher"
            self.assertEqual(self.client.get("/api/fees/notified-today").status_code, 401)

    # ---- warning before sending again ----
    def test_second_manual_reminder_same_day_needs_confirmation(self):
        self._manual(family_id="fam-a")
        again = self._manual(family_id="fam-a")
        self.assertEqual(again.status_code, 409)
        body = again.get_json()
        self.assertTrue(body["already_notified_today"])
        self.assertEqual(body["last"]["source"], "manual")
        self.assertEqual(self.pushes, [])
        confirmed = self._manual(family_id="fam-a", resend_confirmed=True)
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(self.pushes, [("fam-a", "PEMS Academy — Fee Overdue")])
        self.assertEqual(len(self._today()["families"]["fam-a"]), 2)

    def test_manual_after_an_automatic_reminder_also_warns(self):
        self._auto()
        again = self._manual(family_id="fam-b")
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.get_json()["last"]["source"], "auto")

    def test_next_day_no_warning(self):
        self._manual(family_id="fam-a")
        self.today = self.TODAY + timedelta(days=1)
        self.assertEqual(self._manual(family_id="fam-a").status_code, 200)

    def test_bulk_preview_sends_nothing_and_names_families_already_reminded(self):
        self._manual(family_id="fam-a")
        preview = self._manual(send_all=True, dry_run=True).get_json()
        self.assertEqual(self.pushes, [])
        self.assertEqual(preview["targets"], 3)
        self.assertEqual(preview["not_yet_notified"], 2)
        self.assertEqual([row["guardian_name"] for row in preview["already_notified_today"]], ["Test Family A"])

    def test_bulk_skips_families_already_reminded_by_default(self):
        self._manual(family_id="fam-a")
        result = self._manual(send_all=True).get_json()
        self.assertEqual(sorted(f for f, _ in self.pushes), ["fam-b", "fam-c"])
        self.assertEqual(result["skipped_notified_today"], 1)
        self.assertEqual((result["families_phone"], result["families_no_device"], result["families_failed"]), (0, 1, 1))

    def test_bulk_can_include_families_already_reminded(self):
        self._manual(family_id="fam-a")
        result = self._manual(send_all=True, include_notified_today=True).get_json()
        self.assertEqual(sorted(f for f, _ in self.pushes), ["fam-a", "fam-b", "fam-c"])
        self.assertEqual(result["skipped_notified_today"], 0)

    def test_paid_family_is_never_counted(self):
        preview = self._manual(send_all=True, dry_run=True).get_json()
        self.assertEqual(preview["targets"], 3)
        self.assertEqual(self._manual(family_id="fam-paid").status_code, 409)
        self.assertNotIn("fam-paid", self._today()["families"])

    # ---- automatic run respects the admin's manual reminder ----
    def test_automatic_run_skips_a_family_reminded_by_hand_today(self):
        self._manual(family_id="fam-a")
        result = self._auto()
        self.assertNotIn("fam-a", [f for f, _ in self.pushes])
        self.assertEqual(sorted(f for f, _ in self.pushes), ["fam-b", "fam-c"])
        self.assertEqual(result["skipped_reminded_by_hand_today"], 1)

    def test_a_log_save_failure_does_not_break_sending(self):
        with patch.object(self.app, "_fee_store_set", side_effect=RuntimeError("storage down")):
            self.assertEqual(self._manual(family_id="fam-a").status_code, 200)
        self.assertEqual(self.pushes, [("fam-a", "PEMS Academy — Fee Overdue")])


if __name__ == "__main__":
    unittest.main()
