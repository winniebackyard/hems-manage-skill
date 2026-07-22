import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from unittest import mock


FORECAST_DIR = Path(__file__).resolve().parents[1] / "scripts" / "forecasting"
sys.path.insert(0, str(FORECAST_DIR))

from forecast_input import ForecastInputError, load_forecast_request  # noqa: E402
from forecast import _select_forecast  # noqa: E402
from model_bundle import ModelBundleError, extract_model_bundle  # noqa: E402
from seasonal_baseline import seasonal_naive_load  # noqa: E402


class ForecastInputTests(unittest.TestCase):
    def _request(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        history = []
        for offset in range(168):
            timestamp = start + timedelta(hours=offset)
            history.append(
                {
                    "timestamp": timestamp.isoformat(),
                    "load": 800 + offset,
                    "pv": max(0, 3000 - abs(timestamp.hour - 12) * 500),
                    "srad": max(0, 900 - abs(timestamp.hour - 12) * 150),
                    "tmax": 28,
                    "tmin": 20,
                    "humidity": 55,
                }
            )
        future = []
        for offset in range(24):
            timestamp = start + timedelta(hours=168 + offset)
            future.append(
                {
                    "timestamp": timestamp.isoformat(),
                    "srad": max(0, 900 - abs(timestamp.hour - 12) * 150),
                    "tmax": 29,
                    "tmin": 21,
                    "humidity": 54,
                }
            )
        return {"series_id": "home-001", "history": history, "future": future}

    def test_loads_valid_168_plus_24_hour_request(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(self._request()), encoding="utf-8")
            request = load_forecast_request(path)

        self.assertEqual(request.series_id, "home-001")
        self.assertEqual(len(request.history), 168)
        self.assertEqual(len(request.future), 24)
        self.assertEqual(request.history[-1].timestamp.hour, 23)

    def test_rejects_non_hourly_history(self):
        payload = self._request()
        payload["history"][50]["timestamp"] = payload["history"][49]["timestamp"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ForecastInputError, "hourly"):
                load_forecast_request(path)

    def test_rejects_wrong_forecast_horizon(self):
        payload = self._request()
        payload["future"].pop()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ForecastInputError, "24"):
                load_forecast_request(path)

    def test_rejects_json_nan_and_infinity(self):
        for invalid in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as directory:
                payload = self._request()
                rendered = json.dumps(payload).replace('"load": 800', f'"load": {invalid}', 1)
                path = Path(directory) / "request.json"
                path.write_text(rendered, encoding="utf-8")
                with self.assertRaisesRegex(ForecastInputError, "non-finite"):
                    load_forecast_request(path)

    def test_rejects_non_finite_numeric_strings_and_profile_values(self):
        for section, key, value in (
            ("history", "load", "NaN"),
            ("future", "srad", "Infinity"),
        ):
            with self.subTest(section=section), tempfile.TemporaryDirectory() as directory:
                payload = self._request()
                payload[section][0][key] = value
                path = Path(directory) / "request.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(ForecastInputError, "finite"):
                    load_forecast_request(path)

        with tempfile.TemporaryDirectory() as directory:
            payload = self._request()
            payload["profile"] = {"load_mean": float("inf")}
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ForecastInputError, "non-finite"):
                load_forecast_request(path)

    def test_rejects_missing_or_inconsistent_timezone(self):
        cases = []
        naive = self._request()
        naive["history"][0]["timestamp"] = "2026-01-01T00:00:00"
        cases.append((naive, "UTC offset"))

        mixed = self._request()
        plus_one = timezone(timedelta(hours=1))
        for record in mixed["future"]:
            record["timestamp"] = datetime.fromisoformat(record["timestamp"]).astimezone(
                plus_one
            ).isoformat()
        cases.append((mixed, "same UTC offset"))

        for payload, message in cases:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "request.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(ForecastInputError, message):
                    load_forecast_request(path)

    def test_rejects_duplicate_timestamp_explicitly(self):
        payload = self._request()
        payload["future"][1]["timestamp"] = payload["future"][0]["timestamp"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ForecastInputError, "duplicate"):
                load_forecast_request(path)

    def test_rejects_values_outside_reasonable_ranges(self):
        cases = (("load", -1), ("srad", 2001), ("humidity", 101), ("tmax", 101))
        for key, value in cases:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                payload = self._request()
                payload["history"][0][key] = value
                path = Path(directory) / "request.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(ForecastInputError, "between"):
                    load_forecast_request(path)

    def test_rejects_inverted_temperature_range_and_invalid_profile(self):
        cases = []
        temperatures = self._request()
        temperatures["future"][0].update({"tmin": 30, "tmax": 20})
        cases.append((temperatures, "tmin"))
        profile = self._request()
        profile["profile"] = {"profile_confidence": 1.1}
        cases.append((profile, "between"))

        for payload, message in cases:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "request.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(ForecastInputError, message):
                    load_forecast_request(path)

    def test_rejects_non_object_profile(self):
        for invalid in (None, [], 0):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as directory:
                payload = self._request()
                payload["profile"] = invalid
                path = Path(directory) / "request.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(ForecastInputError, "profile must be an object"):
                    load_forecast_request(path)


class ModelBundleTests(unittest.TestCase):
    def test_extracts_required_model_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "model.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("model/config.json", "{}")
                bundle.writestr("model/weights.h5", "weights")

            extracted = extract_model_bundle(
                archive,
                root / "cache",
                required_files=("config.json", "weights.h5"),
            )

            self.assertEqual((extracted / "config.json").read_text(), "{}")
            self.assertEqual((extracted / "weights.h5").read_text(), "weights")

    def test_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "model.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("../outside.txt", "bad")

            with self.assertRaisesRegex(ModelBundleError, "unsafe"):
                extract_model_bundle(archive, root / "cache")

    def test_rejects_pickle_from_untrusted_bundle_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "model.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("scaler.pkl", b"not actually a pickle")

            with self.assertRaisesRegex(ModelBundleError, "Untrusted.*pickle"):
                extract_model_bundle(archive, root / "cache")

    def test_expected_sha256_allows_verified_pickle_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "model.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("scaler.save", b"trusted test fixture")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()

            extracted = extract_model_bundle(
                archive,
                root / "cache",
                expected_sha256=digest,
                required_files=("scaler.save",),
            )

            self.assertEqual((extracted / "scaler.save").read_bytes(), b"trusted test fixture")

    def test_rejects_sha256_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "model.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("config.json", "{}")

            with self.assertRaisesRegex(ModelBundleError, "SHA-256 mismatch"):
                extract_model_bundle(archive, root / "cache", expected_sha256="0" * 64)

    def test_explicit_environment_switch_allows_unverified_pickle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "model.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("scaler.joblib", b"trusted by operator")

            with mock.patch.dict(os.environ, {"HEMS_ALLOW_UNSAFE_MODEL_PICKLE": "1"}):
                extracted = extract_model_bundle(archive, root / "cache")

            self.assertTrue((extracted / "scaler.joblib").is_file())

    def test_bundled_pickle_models_remain_trusted(self):
        models = Path(__file__).resolve().parents[1] / "assets" / "models"
        cases = (
            (models / "PV_model.zip", "prediction_meta.pkl"),
            (models / "load_model.zip", "scaler.save"),
        )
        with tempfile.TemporaryDirectory() as directory:
            for archive, required in cases:
                with self.subTest(archive=archive.name):
                    extracted = extract_model_bundle(
                        archive, Path(directory) / "cache", required_files=(required,)
                    )
                    self.assertTrue((extracted / required).is_file())

    def test_reextracts_a_tampered_cache_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "model.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("scaler.save", b"original")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            extracted = extract_model_bundle(
                archive, root / "cache", expected_sha256=digest
            )
            (extracted / "scaler.save").write_bytes(b"tampered")

            extracted = extract_model_bundle(
                archive, root / "cache", expected_sha256=digest
            )

            self.assertEqual((extracted / "scaler.save").read_bytes(), b"original")


class SeasonalBaselineTests(unittest.TestCase):
    def _load_request(self, load_value=None):
        payload = ForecastInputTests()._request()
        for index, record in enumerate(payload["history"]):
            record["load"] = load_value if load_value is not None else 100 + index
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            return load_forecast_request(path)

    def test_seasonal_naive_returns_24_ordered_quantiles(self):
        request = self._load_request()

        points = seasonal_naive_load(request)

        self.assertEqual(len(points), 24)
        self.assertEqual(
            [point["timestamp"] for point in points],
            [record.timestamp.isoformat() for record in request.future],
        )
        for point in points:
            self.assertLessEqual(point["p10"], point["p50"])
            self.assertLessEqual(point["p50"], point["p90"])

    def test_constant_history_produces_constant_quantiles(self):
        request = self._load_request(load_value=4.25)

        points = seasonal_naive_load(request)

        for point in points:
            self.assertEqual((point["p10"], point["p50"], point["p90"]), (4.25,) * 3)

    def test_scale_guard_replaces_materially_low_and_high_model_points(self):
        request = self._load_request(load_value=100.0)
        for p50 in (9.99, 1000.01):
            with self.subTest(p50=p50):
                learned = [
                    {
                        "timestamp": record.timestamp.isoformat(),
                        "p10": p50,
                        "p50": p50,
                        "p90": p50,
                    }
                    for record in request.future
                ]

                method, points, warnings = _select_forecast("load", request, learned)

                self.assertEqual(method, "seasonal_naive_scale_guard")
                self.assertIsNot(points, learned)
                self.assertEqual(len(points), 24)
                self.assertTrue(any("scale_differs_materially" in item for item in warnings))

    def test_model_at_scale_boundaries_remains_learned(self):
        request = self._load_request(load_value=100.0)
        for p50 in (10.0, 1000.0):
            with self.subTest(p50=p50):
                learned = [
                    {
                        "timestamp": record.timestamp.isoformat(),
                        "p10": p50,
                        "p50": p50,
                        "p90": p50,
                    }
                    for record in request.future
                ]

                method, points, warnings = _select_forecast("load", request, learned)

                self.assertEqual(method, "learned_model")
                self.assertIs(points, learned)
                self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()
