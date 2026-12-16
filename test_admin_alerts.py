"""Admin alerts: every parent request reaches the admin's devices and in-app list, once, and never
parents or teachers. Fake data only."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SUB = {"endpoint": "https://push.example/admin-1", "keys": {"p256dh": "BP" + "A" * 85, "auth": "A" * 22}}


class AdminAlertTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(directory / "store.json")))
        self.enterContext(patch.object(app, "NOTIF_HISTORY_FILE", str(directory / "hist.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2027, 1, 5)))
        self.enterContext(patch.object(app, "load_classes", return_value=["Class 10", "1st Year"]))
        self.students = [{"id": "s1", "name": "Hira", "class_level": "1st Year", "family_id": "f2",
                          "selected_subjects": [], "subjects_mode": "ALL", "is_active": True}]
        self.families = [{"id": "f2", "guardian_name": "Rana Family", "custom_due_day": 10}]
        self.enterContext(patch.object(app, "fetch_all", side_effect=lambda table, params=None: (
            self.students if table == "students" else self.families, None)))
        self.enterContext(patch.object(app, "_fetch_student_with_family", return_value=self.students[0]))
        self.family_pushes, self.teacher_pushes, self.admin_deliveries = [], [], []
        self.enterContext(patch.object(app, "send_push_to_family", side_effect=lambda *a, **k: self.family_pushes.append(a) or {"sent": 1}))
        self.enterContext(patch.object(app, "send_push_to_teacher", side_effect=lambda *a, **k: self.teacher_pushes.append(a) or {"sent": 1}))
        self.enterContext(patch.object(app, "send_push_to_all_teachers", side_effect=lambda *a, **k: self.teacher_pushes.append(a) or {"sent": 1}))
        self.enterContext(patch.object(app, "webpush", object()))
        self.enterContext(patch.object(app, "VAPID_PUBLIC_KEY", "pub"))
        self.enterContext(patch.object(app, "VAPID_PRIVATE_KEY", "priv"))
        self.deliver_result = "sent"
        self.enterContext(patch.object(app, "_deliver_single_push", side_effect=lambda sub, payload, **k: (
            self.admin_deliveries.append((sub["endpoint"], payload)) or (self.deliver_result, sub["endpoint"], None))))
        self.admin = app.app.test_client()
        self.parent = app.app.test_client()
        with self.parent.session_transaction() as sess:
            sess["parent_family_id"] = "f2"
        self.admin.post("/api/admin/push/subscribe", json={"subscription": SUB})

    def alerts(self):
        return self.admin.get("/api/admin/notifications").get_json()

    def open_test(self, **extra):
        self.app._fee_store_set("parent_enrollment_options", {"show_packages": True})
        body = {"title": "Mock", "date": "2027-01-20", "classes": ["1st Year"], "subjects": ["Maths", "Physics"],
                "package_mode": "PACKAGES", "price_tuition_test": 1350, "price_test_only": 2200, "show_to_parents": True,
                "notify": False, **extra}
        return self.admin.post("/api/test-sessions", json=body).get_json()["session"]["id"]

    def test_device_can_subscribe_check_and_unsubscribe(self):
        status = self.admin.post("/api/admin/push/status", json={"endpoint": SUB["endpoint"]}).get_json()
        self.assertTrue(status["subscribed"])
        self.assertFalse(self.admin.post("/api/admin/push/status", json={"endpoint": "https://other"}).get_json()["subscribed"])
        self.admin.post("/api/admin/push/subscribe", json={"subscription": SUB})      # again: still one device
        self.assertEqual(len(self.app.load_admin_push_subscriptions()), 1)
        self.admin.post("/api/admin/push/unsubscribe", json={"endpoint": SUB["endpoint"]})
        self.assertEqual(self.app.load_admin_push_subscriptions(), [])
        self.assertEqual(self.admin.post("/api/admin/push/subscribe", json={"subscription": {"endpoint": "x"}}).status_code, 400)

    def test_only_the_admin_can_use_admin_alert_routes(self):
        with patch.object(self.app, "_auth_enabled", return_value=True):
            for route in ("/api/admin/push/subscribe", "/api/admin/push/status", "/api/admin/push/unsubscribe"):
                self.assertEqual(self.parent.post(route, json={}).status_code, 401, route)
            self.assertEqual(self.parent.get("/api/admin/notifications").status_code, 401)
            with self.admin.session_transaction() as sess:
                sess["role"] = "teacher"
            self.assertEqual(self.admin.get("/api/admin/notifications").status_code, 401)
            with self.admin.session_transaction() as sess:
                sess["role"] = "admin"
            self.assertEqual(self.admin.get("/api/admin/notifications").status_code, 200)

    def test_package_request_alerts_admin_once_with_names(self):
        sid = self.open_test()
        send = lambda: self.parent.put("/api/parent/enrollment-request/s1", json={"kind": "TEST_ONLY", "session_id": sid, "package": "TEST_ONLY"})
        self.assertEqual(send().status_code, 200)
        rows = self.alerts()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "New test package request")
        self.assertIn("Rana Family: Hira (1st Year) asked for Test only for Mock", rows[0]["body"])
        self.assertEqual(len(self.admin_deliveries), 1)
        self.assertIn("go=fees", self.admin_deliveries[0][1])
        send()                                                   # the same request again: no second alert
        self.assertEqual(len(self.alerts()), 1)
        self.parent.put("/api/parent/enrollment-request/s1", json={"kind": "TEST_WITH_TUITION", "session_id": sid, "package": "TUITION_TEST"})
        self.assertEqual(len(self.alerts()), 2)                  # a changed request is news

    def test_nothing_goes_to_parents_or_teachers(self):
        sid = self.open_test()
        self.parent.put("/api/parent/enrollment-request/s1", json={"kind": "TEST_ONLY", "session_id": sid, "package": "TEST_ONLY"})
        self.assertEqual(self.family_pushes, [])
        self.assertEqual(self.teacher_pushes, [])

    def test_skip_and_subject_change_requests_alert_admin(self):
        self.app._fee_store_set("test_sessions", [{"id": "s", "title": "Mock", "date": "2027-01-20", "classes": ["1st Year"],
                                                   "subjects": ["Maths", "Physics"], "compulsory": True}])
        self.app._fee_store_set("test_fees", [{"id": "fee1", "session_id": "s", "family_id": "f2", "student_id": "s1",
                                               "student_name": "Hira", "title": "Mock", "subjects": ["Maths", "Physics"],
                                               "amount": 1000, "billing_month": "2027-01", "due_date": "2027-01-18",
                                               "status": "PENDING", "audience": "member"}])
        with patch.object(self.app.fee_plan, "compute_test_fee", return_value={"ok": True, "fee": 600}):
            self.parent.post("/api/parent/test-fee/fee1/change", json={"action": "subjects", "subjects": ["Maths"], "preview": True})
            self.assertEqual(self.alerts(), [])                  # a preview is not a request
            self.parent.post("/api/parent/test-fee/fee1/change", json={"action": "subjects", "subjects": ["Maths"]})
            self.parent.post("/api/parent/test-fee/fee1/change", json={"action": "subjects", "subjects": ["Maths"]})
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("Rs. 1,000 becomes Rs. 600", self.alerts()[0]["body"])
        self.parent.post("/api/parent/test-fee/fee1/change", json={"action": "skip"})
        rows = self.alerts()
        self.assertEqual((len(rows), rows[0]["title"]), (2, "Test fee change request"))
        self.assertIn("not sitting", rows[0]["body"])

    def test_history_is_capped_and_dead_devices_are_removed(self):
        for i in range(55):
            self.app.send_push_to_admins("t", f"b{i}")
        self.assertEqual(len(self.alerts()), 50)
        self.deliver_result = "expired"
        self.app.send_push_to_admins("t", "gone")
        self.assertEqual(self.app.load_admin_push_subscriptions(), [])


if __name__ == "__main__":
    unittest.main()
