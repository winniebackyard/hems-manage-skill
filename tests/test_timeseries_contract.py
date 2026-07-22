import sys
import unittest
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
TIMESERIES_DIR = SCRIPTS_DIR / "timeseries"
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(TIMESERIES_DIR))

from analyze_timeseries import analyze_timeseries  # noqa: E402
from generate_examples import timeseries_example  # noqa: E402
from reconcile import reconcile_timeseries  # noqa: E402


class TimeseriesContractTests(unittest.TestCase):
    def test_analysis_and_reconciliation_share_interval_energy_contract(self):
        payload = timeseries_example()

        analysis = analyze_timeseries(payload)
        reconciliation = reconcile_timeseries(payload)

        self.assertEqual(analysis["period"]["analyzed_hours"], 24.0)
        self.assertEqual(reconciliation["period"]["analyzed_hours"], 24.0)
        self.assertEqual(
            analysis["period"]["analyzed_interval_count"],
            reconciliation["period"]["valid_interval_count"],
        )
        self.assertEqual(analysis["energy"], reconciliation["energy"])
        self.assertEqual(analysis["period"]["end"], payload["period_end"])
        self.assertEqual(reconciliation["period"]["end"], payload["period_end"])

    def test_last_point_is_not_implicitly_extended(self):
        payload = timeseries_example()
        payload.pop("period_end")

        analysis = analyze_timeseries(payload)
        reconciliation = reconcile_timeseries(payload)

        self.assertEqual(analysis["period"]["analyzed_hours"], 23.0)
        self.assertEqual(reconciliation["period"]["analyzed_hours"], 23.0)
        self.assertEqual(analysis["energy"], reconciliation["energy"])

    def test_analysis_and_reconciliation_preserve_provenance(self):
        payload = timeseries_example()
        payload["provenance"] = {
            "adapter_schema_version": "hems-ingestion-v1",
            "source_type": "csv",
            "source_id": "meter-export",
        }

        analysis = analyze_timeseries(payload)
        reconciliation = reconcile_timeseries(payload)

        self.assertEqual(analysis["provenance"], payload["provenance"])
        self.assertEqual(reconciliation["provenance"], payload["provenance"])


if __name__ == "__main__":
    unittest.main()
