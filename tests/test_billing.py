import math
import sys
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
BILLING_DIR = SKILL_DIR / "scripts" / "billing"
sys.path.insert(0, str(BILLING_DIR))

from billing_engine import BillingInputError, calculate_bill  # noqa: E402


class BillingTests(unittest.TestCase):
    def _request(self):
        return {
            "schema_version": "hems-billing-v1",
            "currency": "CNY",
            "points": [
                {"timestamp": "2026-07-01T00:00:00+08:00", "import_kwh": 10, "export_kwh": 2}
            ],
            "tariff": {"import_rate_per_kwh": 0.5, "export_rate_per_kwh": 0.2},
        }

    def test_flat_rate_fixed_export_and_tax(self):
        request = self._request()
        request["tariff"].update(
            {"fixed_charges": [{"name": "service", "amount": 5}], "tax_rate": 0.1}
        )
        result = calculate_bill(request)

        self.assertEqual(result["subtotal"], 9.6)
        self.assertEqual(result["tax"], 1.0)
        self.assertEqual(result["total"], 10.6)
        self.assertEqual(result["coverage"]["overall_energy"], 1.0)
        self.assertEqual(result["schema_version"], "hems-bill-v1")
        self.assertEqual(
            [item["category"] for item in result["line_items"]],
            ["import_energy", "export_credit", "fixed_charge", "tax"],
        )

    def test_time_of_use_rates(self):
        request = {
            "currency": "CNY",
            "points": [
                {"timestamp": "2026-07-01T09:00:00+08:00", "import_kwh": 1},
                {"timestamp": "2026-07-01T23:00:00+08:00", "import_kwh": 1},
            ],
            "tariff": {
                "time_of_use": [
                    {"name": "peak", "start": "08:00", "end": "22:00", "import_rate_per_kwh": 0.8},
                    {
                        "name": "off-peak",
                        "start": "22:00",
                        "end": "08:00",
                        "import_rate_per_kwh": 0.3,
                    },
                ]
            },
        }
        result = calculate_bill(request)

        self.assertEqual(result["total"], 1.1)
        self.assertEqual({item["name"] for item in result["line_items"]}, {"peak", "off-peak"})

    def test_overnight_window_uses_start_weekday(self):
        request = {
            "currency": "CNY",
            "points": [{"timestamp": "2026-07-07T02:00:00+08:00", "import_kwh": 2}],
            "tariff": {
                "time_of_use": [
                    {
                        "name": "monday night",
                        "days": [1],
                        "start": "22:00",
                        "end": "06:00",
                        "import_rate_per_kwh": 0.25,
                    }
                ]
            },
        }
        self.assertEqual(calculate_bill(request)["total"], 0.5)

    def test_progressive_tiers(self):
        request = self._request()
        request["points"][0]["import_kwh"] = 150
        request["points"][0]["export_kwh"] = 0
        request["tariff"] = {
            "tiers": [
                {"up_to_kwh": 100, "rate_per_kwh": 0.5},
                {"up_to_kwh": None, "rate_per_kwh": 0.8},
            ]
        }
        result = calculate_bill(request)

        self.assertEqual(result["total"], 90.0)
        self.assertEqual([item["quantity"] for item in result["line_items"]], [100.0, 50.0])

    def test_demand_charge_uses_period_peak(self):
        request = self._request()
        request["points"] = [
            {"timestamp": "2026-07-01T00:00:00+08:00", "demand_kw": 3},
            {"timestamp": "2026-07-01T00:30:00+08:00", "demand_kw": 4},
        ]
        request["tariff"] = {"demand_charge": {"name": "monthly peak", "rate_per_kw": 10}}
        result = calculate_bill(request)

        self.assertEqual(result["total"], 40.0)
        self.assertEqual(result["line_items"][0]["quantity"], 4.0)

    def test_missing_rate_reports_partial_coverage(self):
        request = self._request()
        request["points"] = [
            {"timestamp": "2026-07-01T09:00:00+08:00", "import_kwh": 1},
            {"timestamp": "2026-07-01T23:00:00+08:00", "import_kwh": 3},
        ]
        request["tariff"] = {
            "time_of_use": [
                {"name": "day", "start": "08:00", "end": "20:00", "import_rate_per_kwh": 1}
            ]
        }
        result = calculate_bill(request)

        self.assertEqual(result["total"], 1.0)
        self.assertEqual(result["coverage"]["import_energy"], 0.25)
        self.assertIn("bill_total_is_partial", result["warnings"])

    def test_rejects_timestamp_without_timezone(self):
        request = self._request()
        request["points"][0]["timestamp"] = "2026-07-01T00:00:00"
        with self.assertRaisesRegex(BillingInputError, "UTC offset"):
            calculate_bill(request)

    def test_rejects_non_finite_number(self):
        request = self._request()
        request["points"][0]["import_kwh"] = math.nan
        with self.assertRaisesRegex(BillingInputError, "finite number"):
            calculate_bill(request)

    def test_rejects_overlapping_time_of_use_rates(self):
        request = self._request()
        request["tariff"] = {
            "time_of_use": [
                {"name": "a", "start": "08:00", "end": "12:00", "import_rate_per_kwh": 1},
                {"name": "b", "start": "11:00", "end": "14:00", "import_rate_per_kwh": 2},
            ]
        }
        with self.assertRaisesRegex(BillingInputError, "overlapping"):
            calculate_bill(request)

    def test_rejects_invalid_tiers(self):
        invalid_tiers = [
            [{"up_to_kwh": 100, "rate_per_kwh": 1}],
            [{"up_to_kwh": None, "rate_per_kwh": 1}, {"up_to_kwh": None, "rate_per_kwh": 2}],
            [
                {"up_to_kwh": 100, "rate_per_kwh": 1},
                {"up_to_kwh": 50, "rate_per_kwh": 2},
                {"up_to_kwh": None, "rate_per_kwh": 3},
            ],
        ]
        for tiers in invalid_tiers:
            with self.subTest(tiers=tiers), self.assertRaises(BillingInputError):
                request = self._request()
                request["tariff"] = {"tiers": tiers}
                calculate_bill(request)

    def test_rejects_unknown_fields_and_schema_versions(self):
        request = self._request()
        request["tariff"]["tax_ratee"] = 0.06
        with self.assertRaisesRegex(BillingInputError, "unknown field"):
            calculate_bill(request)

        request = self._request()
        request["points"][0]["import_kwhh"] = 10
        with self.assertRaisesRegex(BillingInputError, "unknown field"):
            calculate_bill(request)

        request = self._request()
        request["schema_version"] = "hems-billing-v999"
        with self.assertRaisesRegex(BillingInputError, "schema_version"):
            calculate_bill(request)


if __name__ == "__main__":
    unittest.main()
