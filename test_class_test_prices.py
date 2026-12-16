"""Test prices set separately for each class. Fake data only: no network, temporary store file."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import fee_plan as fp


def lists_with_class_prices():
    return fp.clean_test_prices([{
        "effective_from": "2026-12-01",
        "member": {"cap": 0, "rates": {"Maths": 150, "Urdu": 100}},
        "walkin": {"cap": 0, "rates": {"Maths": 250, "Urdu": 150}},
        "classes": {
            "Class 10": {"member": {"cap": 0, "rates": {"Maths": 200, "Urdu": 120}},
                         "walkin": {"cap": 0, "rates": {"Maths": 300, "Urdu": 180}}},
            "1st Year": {"member": {"cap": 500, "rates": {"Maths": 400, "Urdu": 400}}},
            "2nd Year": {"member": {"cap": 0, "rates": {}}},
        },
    }])


class ClassPriceRulesTests(unittest.TestCase):
    def fee(self, class_level, audience="member", subjects=("Maths", "Urdu")):
        return fp.compute_test_fee(lists_with_class_prices(), date(2026, 12, 20), audience, list(subjects), class_level)["fee"]

    def test_each_class_uses_its_own_prices(self):
        self.assertEqual(self.fee("Class 10"), 320)
        self.assertEqual(self.fee("Class 10", "walkin"), 480)
        self.assertEqual(self.fee("1st Year"), 500)   # its own cap applies

    def test_class_without_prices_keeps_the_default_prices(self):
        for class_level in ("Class 9", "2nd Year", None):
            self.assertEqual(self.fee(class_level), 250)
            self.assertEqual(self.fee(class_level, "walkin"), 400)

    def test_class_with_only_one_audience_falls_back_for_the_other(self):
        self.assertEqual(self.fee("1st Year", "walkin"), 400)

    def test_old_lists_without_classes_still_work_and_are_not_changed(self):
        old = fp.default_test_prices()
        cleaned = fp.clean_test_prices(old)
        self.assertEqual(cleaned, old)
        self.assertNotIn("classes", cleaned[0])
        self.assertTrue(fp.compute_test_fee(old, date(2026, 12, 20), "member", ["Maths"], "Class 10")["ok"])

    def test_class_prices_are_cleaned_and_empty_classes_dropped(self):
        classes = lists_with_class_prices()[0]["classes"]
        self.assertEqual(sorted(classes), ["1st Year", "Class 10"])
        with self.assertRaises(ValueError):
            fp.clean_test_prices([{"effective_from": "2026-12-01", "member": {"rates": {}}, "walkin": {"rates": {}},
                                   "classes": {"Class 9": {"member": {"rates": {"Maths": -5}}}}}])
        with self.assertRaises(ValueError):
            fp.clean_test_prices([{"effective_from": "2026-12-01", "member": {"rates": {}}, "walkin": {"rates": {}},
                                   "classes": ["Class 9"]}])


class ClassPriceAppTests(unittest.TestCase):
    def setUp(self):
        import app

        self.app = app
        self.enterContext(patch.dict(app.app.config, {"TESTING": True}))
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(app, "FEE_STORE_FILE", str(Path(directory) / "store.json")))
        self.enterContext(patch.object(app, "pkt_today", return_value=date(2026, 12, 11)))
        self.client = app.app.test_client()
        self.url = "/api/fee-plan/settings"

    def test_admin_saves_class_prices_without_touching_the_active_list(self):
        active = self.app.load_test_prices()
        future = {"effective_from": "2027-01-01", "member": active[0]["member"], "walkin": active[0]["walkin"],
                  "classes": {"Class 10": {"member": {"cap": 0, "rates": {"Maths": 200}}}}}
        saved = self.client.post(self.url, json={"test_prices": [*active, future]})
        self.assertEqual(saved.status_code, 200, saved.get_json())
        stored = self.client.get(self.url).get_json()["test_prices"]
        self.assertEqual(stored[0], active[0])
        self.assertEqual(stored[1]["classes"]["Class 10"]["member"]["rates"], {"Maths": 200})
        # Changing a class price inside the list already in effect is refused, like any active price.
        changed = {**active[0], "classes": {"Class 10": {"member": {"cap": 0, "rates": {"Maths": 999}}}}}
        self.assertEqual(self.client.post(self.url, json={"test_prices": [changed]}).status_code, 400)

    def test_session_fees_use_each_students_class_and_old_fees_are_untouched(self):
        app = self.app
        app._fee_store_set("test_price_lists", lists_with_class_prices())
        app._fee_store_set("test_fees", [{"id": "old", "session_id": "earlier", "student_id": "x", "amount": 777,
                                          "status": "PENDING"}])
        students = [{"id": "s9", "family_id": "f", "class_level": "Class 9", "name": "A"},
                    {"id": "s10", "family_id": "f", "class_level": "Class 10", "name": "B"},
                    {"id": "s1", "family_id": "f", "class_level": "1st Year", "name": "C"}]
        session = {"id": "t1", "date": "2026-12-20", "title": "Mock", "compulsory": True,
                   "classes": ["Class 9", "Class 10", "1st Year"], "subjects": ["Maths", "Urdu"]}
        families = [{"id": "f", "custom_due_day": 10}]
        with patch.object(app, "fetch_all", side_effect=lambda table, _: (students if table == "students" else families, None)):
            rows, error = app._generate_session_fees(session, "2026-12", "2026-12-20", [])
        self.assertIsNone(error, rows)
        amounts = {row["student_id"]: row["amount"] for row in rows}
        self.assertEqual(amounts, {"s9": 250, "s10": 320, "s1": 500})
        self.assertEqual(app.load_test_fees()[0]["amount"], 777)

    def test_parent_view_shows_the_students_own_class_prices(self):
        app = self.app
        app._fee_store_set("test_price_lists", lists_with_class_prices())
        students = {"s10": {"id": "s10", "family_id": "f", "class_level": "Class 10", "name": "B"},
                    "s9": {"id": "s9", "family_id": "f", "class_level": "Class 9", "name": "A"}}
        for sid, expected in (("s10", 200), ("s9", 150)):
            with self.client.session_transaction() as flask_session:
                flask_session["parent_family_id"] = "f"
            with patch.object(app, "_fetch_student_with_family", return_value=students[sid]):
                body = self.client.get(f"/api/parent/test-subjects/{sid}").get_json()
            self.assertEqual(body["pricing"]["rates"]["Maths"], expected, body)


if __name__ == "__main__":
    unittest.main()
