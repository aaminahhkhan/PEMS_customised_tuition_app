"""Overdue messages, unpaid-only manual reminders and reminders for test and one-off fees.
Fake data only: no network, temporary store files, phone pushes replaced by a recorder."""
import json
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch


def response(payload, ok=True, status_code=200):
    return Mock(ok=ok, status_code=status_code, json=lambda: payload, text=json.dumps(payload))


class OverdueReminderTests(unittest.TestCase):
    TODAY = date(2027, 1, 5)

    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "NOTIF_HISTORY_FILE", str(directory / "hist.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=self.TODAY))
        self.enterContext(patch.object(app, "pkt_now", return_value=datetime(2027, 1, 5, 10, 0)))
        self.enterContext(patch.object(app, "OVERDUE_MODE_ENABLED", True))
        self.client = app.app.test_client()
        self.pushes = []
        self.log = {}
        self.enterContext(patch.object(app, "send_push_to_family", side_effect=self._push))
        self.families = [
            {"id": "due", "guardian_name": "Due", "guardian_phone": "0300", "custom_monthly_fee": 3000, "custom_due_day": 10, "students": []},
            {"id": "late", "guardian_name": "Late", "guardian_phone": "0300", "custom_monthly_fee": 3000, "custom_due_day": 1, "students": []},
            {"id": "paid", "guardian_name": "Paid", "guardian_phone": "0300", "custom_monthly_fee": 3000, "custom_due_day": 1, "students": []},
            {"id": "wait", "guardian_name": "Wait", "guardian_phone": "0300", "custom_monthly_fee": 3000, "custom_due_day": 1, "students": []},
            {"id": "off", "guardian_name": "Off", "guardian_phone": "0300", "custom_monthly_fee": 3000, "custom_due_day": 1, "is_active": False,
             "students": [{"id": "o1", "is_active": False, "custom_monthly_fee": 3000}]},
            {"id": "zero", "guardian_name": "Zero", "guardian_phone": "0300", "custom_monthly_fee": 0, "custom_due_day": 15, "students": []},
        ]
        self.invoices = [{"family_id": "paid", "student_id": None, "month_year": "January 2027", "status": "PAID"},
                         {"family_id": "wait", "student_id": None, "month_year": "January 2027", "status": "VERIFICATION_PENDING"}]

    def _push(self, family_id, title, body, *args, **kwargs):
        self.pushes.append((family_id, title, body))
        return {"sent": 1, "failed": 0, "no_subscription": 0}

    def _fake_get(self, url, **kwargs):
        return response(self.families if url.endswith("/families") else self.invoices)

    def _auto(self, today=None):
        self.pushes.clear()
        with patch.object(self.app, "_sb_get", side_effect=self._fake_get), \
             patch.object(self.app, "webpush", object()), \
             patch.object(self.app, "VAPID_PUBLIC_KEY", "pub"), patch.object(self.app, "VAPID_PRIVATE_KEY", "priv"), \
             patch.object(self.app, "SUPABASE_URL", "https://fake.invalid"), patch.object(self.app, "SUPABASE_KEY", "key"), \
             patch.object(self.app, "load_reminder_log", side_effect=lambda: dict(self.log)), \
             patch.object(self.app, "save_reminder_log", side_effect=lambda data: self.log.update(data)), \
             patch.object(self.app, "load_push_subscriptions", return_value=[]):
            return self.app.run_due_date_auto_reminders(today or self.TODAY)

    def _add_fee(self, family_id, due, status="PENDING", amount=500, billing_month="2027-01", fee_id=None):
        fees = self.app.load_test_fees()
        fees.append({"id": fee_id or f"fee-{len(fees)}", "family_id": family_id, "student_name": "Ali", "title": "Trip",
                     "amount": amount, "status": status, "due_date": due, "billing_month": billing_month})
        self.app._fee_store_set("test_fees", fees)

    # ---- overdue message ----
    def test_after_the_due_day_the_message_says_overdue_and_before_it_does_not(self):
        self._auto()
        by_family = {family: (title, body) for family, title, body in self.pushes}
        self.assertEqual(sorted(by_family), ["due", "late"])
        self.assertEqual(by_family["late"][0], "PEMS Academy — Fee Overdue")
        self.assertIn("is overdue", by_family["late"][1])
        self.assertIn("due on the 1st", by_family["late"][1])
        self.assertEqual(by_family["due"][0], "PEMS Academy — Fee Reminder")
        self.assertNotIn("overdue", by_family["due"][1])

    def test_paid_waiting_and_deactivated_families_get_nothing(self):
        self._auto()
        self.assertTrue({"paid", "wait", "off", "zero"}.isdisjoint({family for family, _, _ in self.pushes}))

    def test_overdue_message_repeats_every_second_day_not_daily(self):
        self._auto()
        self.assertIn("late", [f for f, _, _ in self.pushes])
        self._auto(date(2027, 1, 6))
        self.assertNotIn("late", [f for f, _, _ in self.pushes])
        self._auto(date(2027, 1, 7))
        self.assertIn("late", [f for f, _, _ in self.pushes])

    def test_admin_ledger_and_parent_portal_show_overdue_without_an_invoice_row(self):
        late = self.families[1]
        self.assertTrue(self.app.is_fee_overdue(late, None, self.TODAY, month_name="January 2027"))
        self.assertFalse(self.app.is_fee_overdue(self.families[0], None, self.TODAY, month_name="January 2027"))
        self.invoices = []

        def fake_get(url, **kwargs):
            if "academy_settings" in url:
                return response([{"online_extra_fee": 100}])
            return response(self.families if "families" in url else [])
        with patch.object(self.app, "_sb_get", side_effect=fake_get):
            ledger = self.client.get("/api/fees").get_json()
        self.assertEqual(sorted(row["family_id"] for row in ledger["defaulters"]), ["late", "paid", "wait"])

    def test_family_paid_child_by_child_is_not_overdue(self):
        kids = [{"id": "k1", "name": "K1", "class_level": "Class 9", "custom_monthly_fee": 1500, "is_active": True},
                {"id": "k2", "name": "K2", "class_level": "Class 9", "custom_monthly_fee": 1500, "is_active": True}]
        self.families = [{"id": "kids", "guardian_name": "Kids", "guardian_phone": "0300", "custom_monthly_fee": 3000,
                          "custom_due_day": 1, "students": kids}]
        paid = lambda sid: {"family_id": "kids", "student_id": sid, "month_year": "January 2027", "status": "PAID"}

        def fake_get(url, **kwargs):
            if "academy_settings" in url:
                return response([{"online_extra_fee": 100}])
            return response(self.families if "families" in url else self.invoices)
        with patch.object(self.app, "_sb_get", side_effect=fake_get):
            self.invoices = [paid("k1"), paid("k2")]
            self.assertEqual(self.client.get("/api/fees").get_json()["defaulters"], [])
            self.invoices = [paid("k1")]
            self.assertEqual([d["family_id"] for d in self.client.get("/api/fees").get_json()["defaulters"]], ["kids"])

    # ---- test and one-off fees ----
    def test_unpaid_extra_fee_reminds_even_a_zero_tuition_family(self):
        self._add_fee("zero", "2027-01-07")        # due in 2 days: inside the 3-day window
        self._add_fee("due", "2027-01-15")         # due in 10 days: too early
        self._add_fee("paid", "2027-01-02", status="PAID")
        self._add_fee("off", "2027-01-02")         # deactivated family
        result = self._auto()
        extra = {family: (title, body) for family, title, body in self.pushes if family == "zero"}
        self.assertEqual(result["extra_fee_reminders"], 1)
        self.assertIn("Trip for Ali (Rs. 500) is due on 07 Jan 2027", extra["zero"][1])
        self.assertEqual([f for f, _, _ in self.pushes].count("due"), 1)   # only the tuition reminder
        self.assertNotIn("paid", [f for f, t, b in self.pushes if "Trip" in b])
        self.assertNotIn("off", [f for f, _, _ in self.pushes])

    def test_overdue_extra_fee_says_overdue_and_waits_two_days(self):
        self._add_fee("zero", "2027-01-02")
        self._auto()
        title, body = next((t, b) for f, t, b in self.pushes if f == "zero")
        self.assertEqual(title, "PEMS Academy — Fee Overdue")
        self.assertIn("was due on 02 Jan 2027", body)
        self._auto(date(2027, 1, 6))
        self.assertNotIn("zero", [f for f, _, _ in self.pushes])
        self._auto(date(2027, 1, 7))
        self.assertIn("zero", [f for f, _, _ in self.pushes])

    def test_extra_fee_in_a_waiting_combined_payment_or_future_month_is_left_alone(self):
        self._add_fee("zero", "2027-01-02", fee_id="inreview")
        self._add_fee("zero", "2027-01-02", billing_month="2027-02", fee_id="later")
        self.app._fee_store_set("combined_online_payments", {"p": {"status": "PENDING", "family_id": "zero",
                                "month": "January 2027", "tuition": 0, "charges": [{"id": "inreview"}]}})
        self._auto()
        self.assertNotIn("zero", [f for f, _, _ in self.pushes])

    def test_several_extra_fees_make_one_message(self):
        self._add_fee("zero", "2027-01-06")
        self._add_fee("zero", "2027-01-07", amount=700)
        self._auto()
        bodies = [b for f, _, b in self.pushes if f == "zero"]
        self.assertEqual(len(bodies), 1)
        self.assertIn("2 test or other fees (Rs. 1,200 in total)", bodies[0])

    # ---- manual reminders ----
    def _manual(self, **body):
        self.pushes.clear()
        with patch.object(self.app, "_sb_get", side_effect=self._fake_get), \
             patch.object(self.app, "load_push_subscriptions", return_value=[]):
            return self.client.post("/api/fees/send-reminder", json=body)

    def test_manual_single_reminder_refuses_a_family_that_owes_nothing(self):
        self.assertEqual(self._manual(family_id="paid").status_code, 409)
        self.assertEqual(self._manual(family_id="zero").status_code, 409)
        self.assertEqual(self.pushes, [])
        ok = self._manual(family_id="late")
        self.assertEqual(ok.status_code, 200)
        self.assertIn("overdue", self.pushes[0][2])

    def test_manual_single_reminder_allowed_for_zero_tuition_family_with_unpaid_test_fee(self):
        self._add_fee("zero", "2027-01-20")
        self.assertEqual(self._manual(family_id="zero").status_code, 200)
        self.assertIn("Trip for Ali", self.pushes[0][2])

    def test_manual_bulk_goes_only_to_unpaid_families(self):
        self._add_fee("zero", "2027-01-20")
        result = self._manual(send_all=True).get_json()
        self.assertEqual(sorted(f for f, _, _ in self.pushes), ["due", "late", "zero"])
        self.assertEqual(result["targets"], 3)


if __name__ == "__main__":
    unittest.main()
