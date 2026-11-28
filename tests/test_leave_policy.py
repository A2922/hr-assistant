import unittest
from datetime import date
from unittest.mock import patch

from app.leave_policy import inspect_leave_policies


class LeavePolicyTests(unittest.TestCase):
    def test_explicit_rules_effective_dates_and_conflicts_are_reported(self):
        documents = [
            {
                "source": "leave-v1.txt",
                "access": "employee",
                "text": (
                    "Effective Date: 2025-01-01\n"
                    "Casual Leave: Every employee gets 12 casual leaves per calendar year.\n"
                    "Sick Leave: Every employee gets 10 sick leaves per calendar year.\n"
                    "Earned Leave: Every employee earns 18 days of earned leave per year.\n"
                    "Apply at least 2 days in advance, except in emergencies.\n"
                    "A medical certificate is required if sick leave exceeds 2 consecutive days.\n"
                    "All leave requests are approved by the reporting manager."
                ),
            },
            {
                "source": "leave-v2.txt",
                "access": "manager",
                "text": (
                    "Effective from 2026-01-01\n"
                    "Apply at least 5 days in advance."
                ),
            },
            {
                "source": "future-policy.txt",
                "access": "employee",
                "text": (
                    "Effective Date: 2027-01-01\n"
                    "Apply at least 30 days in advance."
                ),
            },
        ]
        with patch("app.leave_policy.load_documents", return_value=documents):
            report = inspect_leave_policies(today=date(2026, 6, 1))

        self.assertTrue(report["review_required"])
        self.assertEqual(report["rules"]["CASUAL"], 12)
        self.assertNotIn("advance_notice_days", report["rules"])
        self.assertEqual(
            next(item for item in report["conflicts"] if item["rule"] == "advance_notice_days")["values"],
            [
                {"value": "2", "sources": ["leave-v1.txt"]},
                {"value": "5", "sources": ["leave-v2.txt"]},
            ],
        )
        future = next(item for item in report["sources"] if item["source"] == "future-policy.txt")
        self.assertFalse(future["current"])
        self.assertEqual(future["rules"], {})


if __name__ == "__main__":
    unittest.main()
