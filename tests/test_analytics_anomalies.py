import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts" / "analytics"))

from detect_anomalies import detect_anomalies  # noqa: E402


def series(start, values, field="load_w", **constant):
    origin = datetime.fromisoformat(start)
    return [
        {"timestamp": (origin + timedelta(hours=index)).isoformat(), field: value, **constant}
        for index, value in enumerate(values)
    ]


class AnomalyDetectionTests(unittest.TestCase):
    def test_detects_sustained_high_load_with_time_evidence(self):
        result = detect_anomalies({
            "points": series("2026-01-01T00:00:00+08:00", [500, 3500, 3600, 400]),
            "thresholds": {"sustained_high_load_w": 3000, "sustained_high_load_minutes": 120},
        })

        event = next(item for item in result["anomalies"] if item["code"] == "sustained_high_load")
        self.assertEqual(event["duration_minutes"], 120)
        self.assertEqual(event["evidence"]["maximum_load_w"], 3600)

    def test_detects_sensor_freeze(self):
        result = detect_anomalies({
            "points": series("2026-01-01T00:00:00Z", [725, 725, 725, 800]),
            "thresholds": {"sensor_freeze_minutes": 180},
        })

        events = [item for item in result["anomalies"] if item["code"] == "sensor_freeze"]
        self.assertEqual(events[0]["evidence"]["field"], "load_w")
        self.assertEqual(events[0]["evidence"]["constant_value_w"], 725)

    def test_detects_daytime_pv_zero(self):
        result = detect_anomalies({
            "points": series("2026-06-01T08:00:00+08:00", [200, 0, 0, 300], field="pv_w"),
            "thresholds": {"pv_zero_minutes": 120},
        })

        event = next(item for item in result["anomalies"] if item["code"] == "pv_daytime_zero")
        self.assertEqual(event["evidence"]["sample_count"], 2)

    def test_detects_pv_clipping_candidate(self):
        result = detect_anomalies({
            "points": series("2026-06-01T09:00:00+08:00", [1000, 1000, 995, 500], field="pv_w"),
            "thresholds": {"pv_clipping_tolerance_pct": 1, "pv_clipping_min_samples": 3},
        })

        event = next(item for item in result["anomalies"] if item["code"] == "pv_clipping_candidate")
        self.assertEqual(event["evidence"]["classification"], "candidate_not_diagnosis")
        self.assertEqual(event["evidence"]["sample_count"], 3)

    def test_detects_complete_channel_energy_flow_residual(self):
        points = series(
            "2026-01-01T12:00:00Z",
            [1000, 1000],
            pv_w=500,
            grid_import_w=800,
            grid_export_w=0,
            battery_charge_w=0,
            battery_discharge_w=0,
        )
        result = detect_anomalies({"points": points})

        event = next(item for item in result["anomalies"] if item["code"] == "energy_flow_residual")
        self.assertEqual(event["evidence"]["maximum_absolute_residual_w"], 300)
        self.assertEqual(result["checks"]["energy_flow_residual"]["complete_sample_count"], 2)

    def test_missing_flow_channels_are_not_assumed_zero(self):
        result = detect_anomalies({
            "points": series("2026-01-01T12:00:00Z", [1000, 1000]),
        })

        self.assertNotIn("energy_flow_residual", result["summary"]["codes"])
        self.assertEqual(result["checks"]["energy_flow_residual"]["status"], "not_evaluated")

    def test_detects_night_baseload_drift_against_explicit_baseline(self):
        result = detect_anomalies({
            "baseline_points": series("2026-01-01T00:00:00+08:00", [100] * 5),
            "points": series("2026-01-08T00:00:00+08:00", [180] * 5),
        })

        event = next(item for item in result["anomalies"] if item["code"] == "night_baseload_drift")
        self.assertEqual(event["evidence"]["absolute_change_w"], 80)
        self.assertEqual(event["evidence"]["percent_change"], 80)
        self.assertEqual(event["evidence"]["baseline_mode"], "explicit")

    def test_rejects_unknown_threshold_and_naive_timestamp(self):
        with self.assertRaisesRegex(ValueError, "unknown thresholds"):
            detect_anomalies({
                "points": series("2026-01-01T00:00:00Z", [1, 2]),
                "thresholds": {"invented": 1},
            })
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            detect_anomalies({
                "points": [
                    {"timestamp": "2026-01-01T00:00:00", "load_w": 1},
                    {"timestamp": "2026-01-01T01:00:00", "load_w": 2},
                ]
            })
        with self.assertRaisesRegex(ValueError, "numeric"):
            detect_anomalies({
                "points": series("2026-01-01T00:00:00Z", [True, 2]),
            })


if __name__ == "__main__":
    unittest.main()
