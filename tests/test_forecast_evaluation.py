import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parents[1]
FORECAST_DIR = SKILL_DIR / "scripts" / "forecasting"
sys.path.insert(0, str(FORECAST_DIR))

from evaluate import ForecastEvaluationError, evaluate_forecast  # noqa: E402


class ForecastEvaluationTests(unittest.TestCase):
    def _points(self, count=3):
        start = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=8)))
        return [
            (start + timedelta(hours=index)).isoformat() for index in range(count)
        ]

    def test_pv_point_metrics_and_hourly_errors(self):
        timestamps = self._points()
        result = evaluate_forecast(
            {
                "model": "pv",
                "actual": [
                    {"timestamp": timestamp, "value": value}
                    for timestamp, value in zip(timestamps, (100, 200, 300))
                ],
                "forecast": [
                    {"timestamp": timestamp, "pv_power": value}
                    for timestamp, value in zip(timestamps, (110, 180, 330))
                ],
            }
        )

        self.assertEqual(result["metrics"]["mae"], 20.0)
        self.assertAlmostEqual(result["metrics"]["rmse"], 21.602469)
        self.assertEqual(result["metrics"]["wape"], 10.0)
        self.assertAlmostEqual(result["metrics"]["bias"], 6.666667)
        self.assertEqual(result["hourly_errors"][1]["error"], -20.0)
        self.assertTrue(result["sufficient_for_evaluation"])

    def test_load_quantile_coverage_and_pinball_loss(self):
        timestamps = self._points(2)
        result = evaluate_forecast(
            {
                "model": "load",
                "actual": [
                    {"timestamp": timestamps[0], "load": 10},
                    {"timestamp": timestamps[1], "load": 30},
                ],
                "forecast": [
                    {"timestamp": timestamps[0], "p10": 8, "p50": 10, "p90": 12},
                    {"timestamp": timestamps[1], "p10": 18, "p50": 20, "p90": 22},
                ],
            }
        )

        quantiles = result["quantile_metrics"]
        self.assertEqual(result["metrics"]["mae"], 5.0)
        self.assertEqual(quantiles["p10_p90_coverage"], 0.5)
        self.assertEqual(quantiles["pinball_loss"]["p10"], 0.7)
        self.assertEqual(quantiles["pinball_loss"]["p50"], 2.5)
        self.assertEqual(quantiles["pinball_loss"]["p90"], 3.7)

    def test_reports_missing_points_and_insufficient_alignment(self):
        timestamps = self._points(4)
        result = evaluate_forecast(
            {
                "model": "pv",
                "actual": [
                    {"timestamp": timestamp, "value": 1} for timestamp in timestamps[:3]
                ],
                "forecast": [
                    {"timestamp": timestamp, "pv_power": 1}
                    for timestamp in timestamps[2:]
                ],
            }
        )

        self.assertEqual(result["matched_points"], 1)
        self.assertEqual(result["alignment_ratio"], 0.25)
        self.assertEqual(result["missing_points"]["actual"], timestamps[3:])
        self.assertEqual(result["missing_points"]["forecast"], timestamps[:2])
        self.assertFalse(result["sufficient_for_evaluation"])

    def test_zero_actuals_return_null_wape(self):
        timestamps = self._points(2)
        result = evaluate_forecast(
            {
                "model": "pv",
                "actual": [{"timestamp": item, "value": 0} for item in timestamps],
                "forecast": [
                    {"timestamp": item, "pv_power": 1} for item in timestamps
                ],
            }
        )
        self.assertIsNone(result["metrics"]["wape"])

    def test_no_overlap_returns_null_metrics(self):
        timestamps = self._points(4)
        result = evaluate_forecast(
            {
                "model": "load",
                "actual": [
                    {"timestamp": item, "value": 1} for item in timestamps[:2]
                ],
                "forecast": [
                    {"timestamp": item, "p10": 0, "p50": 1, "p90": 2}
                    for item in timestamps[2:]
                ],
            }
        )
        self.assertEqual(result["matched_points"], 0)
        self.assertIsNone(result["metrics"]["mae"])
        self.assertIsNone(result["quantile_metrics"]["p10_p90_coverage"])

    def test_rejects_naive_or_different_timezone_offsets(self):
        timestamps = self._points(2)
        with self.assertRaisesRegex(ForecastEvaluationError, "UTC offset"):
            evaluate_forecast(
                {
                    "model": "pv",
                    "actual": [{"timestamp": "2026-01-01T00:00:00", "value": 1}],
                    "forecast": [{"timestamp": timestamps[0], "pv_power": 1}],
                }
            )
        with self.assertRaisesRegex(ForecastEvaluationError, "same UTC offset"):
            evaluate_forecast(
                {
                    "model": "pv",
                    "actual": [{"timestamp": timestamps[0], "value": 1}],
                    "forecast": [
                        {"timestamp": "2025-12-31T16:00:00+00:00", "pv_power": 1}
                    ],
                }
            )

    def test_rejects_non_hourly_duplicate_and_unsorted_timestamps(self):
        cases = (
            (["2026-01-01T00:30:00+08:00"], "hourly boundary"),
            (["2026-01-01T00:00:00+08:00"] * 2, "unique"),
            (["2026-01-01T01:00:00+08:00", "2026-01-01T00:00:00+08:00"], "increasing"),
        )
        for timestamps, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                ForecastEvaluationError, message
            ):
                evaluate_forecast(
                    {
                        "model": "pv",
                        "actual": [
                            {"timestamp": timestamp, "value": 1}
                            for timestamp in timestamps
                        ],
                        "forecast": [
                            {"timestamp": "2026-01-01T02:00:00+08:00", "pv_power": 1}
                        ],
                    }
                )

    def test_rejects_non_finite_negative_and_boolean_values(self):
        timestamp = self._points(1)[0]
        for invalid in (float("nan"), float("inf"), -1, True):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(
                ForecastEvaluationError, "finite|numeric"
            ):
                evaluate_forecast(
                    {
                        "model": "pv",
                        "actual": [{"timestamp": timestamp, "value": invalid}],
                        "forecast": [{"timestamp": timestamp, "pv_power": 1}],
                    }
                )

    def test_rejects_crossed_load_quantiles(self):
        timestamp = self._points(1)[0]
        with self.assertRaisesRegex(ForecastEvaluationError, "p10 <= p50 <= p90"):
            evaluate_forecast(
                {
                    "model": "load",
                    "actual": [{"timestamp": timestamp, "value": 1}],
                    "forecast": [
                        {"timestamp": timestamp, "p10": 2, "p50": 1, "p90": 3}
                    ],
                }
            )

    def test_rejects_unknown_model_and_missing_fields(self):
        timestamp = self._points(1)[0]
        with self.assertRaisesRegex(ForecastEvaluationError, "model"):
            evaluate_forecast({"model": "wind", "actual": [], "forecast": []})
        with self.assertRaisesRegex(ForecastEvaluationError, "must include"):
            evaluate_forecast(
                {
                    "model": "pv",
                    "actual": [{"timestamp": timestamp}],
                    "forecast": [{"timestamp": timestamp, "pv_power": 1}],
                }
            )

    def test_cli_writes_success_payload(self):
        timestamps = self._points(2)
        payload = {
            "model": "pv",
            "actual": [{"timestamp": item, "value": 1} for item in timestamps],
            "forecast": [
                {"timestamp": item, "pv_power": 1} for item in timestamps
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "input.json"
            output_path = Path(directory) / "output.json"
            input_path.write_text(json.dumps(payload), encoding="utf-8")
            completed = subprocess.run(
                [
                    sys.executable,
                    str(FORECAST_DIR / "evaluate.py"),
                    "--input",
                    str(input_path),
                    "--output",
                    str(output_path),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            result = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(completed.returncode, 0)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["schema_version"], "hems-forecast-evaluation-v1")


if __name__ == "__main__":
    unittest.main()
