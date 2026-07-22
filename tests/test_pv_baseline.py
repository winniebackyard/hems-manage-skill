import sys
import unittest
from pathlib import Path

import numpy as np


FORECAST_DIR = Path(__file__).resolve().parents[1] / "scripts" / "forecasting"
sys.path.insert(0, str(FORECAST_DIR))

from pv_baseline import (  # noqa: E402
    apply_postprocessing,
    baseline_scale_factor,
    history_scale,
    potential_envelope_baseline,
    temperature_factor,
)


class PVBaselineTests(unittest.TestCase):
    def setUp(self):
        self.hours = np.tile(np.arange(24), 7)
        daylight = np.maximum(0.0, 900.0 - np.abs(self.hours - 12) * 150.0)
        self.srad = daylight.astype(np.float32)
        self.pv = (self.srad * 2.0).astype(np.float32)
        self.future_hours = np.arange(24)
        self.future_srad = np.maximum(
            0.0, 900.0 - np.abs(self.future_hours - 12) * 150.0
        ).astype(np.float32)

    def test_history_scale_uses_shared_configurable_formula(self):
        config = {"scale_min_srad": 200.0, "scale_min_points": 3}
        self.assertAlmostEqual(history_scale(self.pv, self.srad, config), 2.0, places=6)

    def test_hourly_availability_changes_future_shape(self):
        pv = self.pv.copy()
        pv[self.hours == 10] *= 0.5
        baseline = potential_envelope_baseline(
            pv,
            self.srad,
            self.hours,
            self.future_srad,
            self.future_hours,
            {
                "potential_avail_min": 0.0,
                "potential_avail_max": 2.0,
                "potential_avail_shrink_k": 0.0,
            },
        )
        self.assertLess(baseline[10], baseline[11])
        self.assertEqual(baseline[0], 0.0)

    def test_temperature_factor_is_applied_and_clipped(self):
        config = {
            "potential_temp_beta": -0.01,
            "potential_temp_clip_min": 0.7,
            "potential_temp_clip_max": 1.1,
        }
        np.testing.assert_allclose(
            temperature_factor([15.0, 25.0, 55.0], config),
            [1.1, 1.0, 0.7],
        )
        cool = potential_envelope_baseline(
            self.pv,
            self.srad,
            self.hours,
            self.future_srad,
            self.future_hours,
            config,
            hist_temp=np.full(168, 25.0),
            fut_temp=np.full(24, 15.0),
        )
        hot = potential_envelope_baseline(
            self.pv,
            self.srad,
            self.hours,
            self.future_srad,
            self.future_hours,
            config,
            hist_temp=np.full(168, 25.0),
            fut_temp=np.full(24, 35.0),
        )
        self.assertGreater(cool[9], hot[9])

    def test_baseline_scale_can_be_disabled_for_old_metadata(self):
        factors = baseline_scale_factor([[2.0]], 1.0, {"use_history_scaled_baseline": False})
        np.testing.assert_array_equal(factors, [[1.0]])

    def test_postprocessing_honors_ramp_switch_and_zeroes_night(self):
        prediction = np.array([100.0, 100.0, 100.0], dtype=np.float32)
        srad = np.array([500.0, 0.0, 500.0], dtype=np.float32)
        no_ramp = apply_postprocessing(
            prediction,
            ["site"],
            srad,
            [0.0],
            {"use_potential_anchor": False, "use_ramp_constraint": False},
        )
        np.testing.assert_array_equal(no_ramp, [100.0, 0.0, 100.0])

        ramped = apply_postprocessing(
            prediction,
            ["site"],
            srad,
            [0.0],
            {
                "use_potential_anchor": False,
                "use_ramp_constraint": True,
                "ramp_min": 10.0,
            },
            global_ramp=10.0,
        )
        np.testing.assert_array_equal(ramped, [10.0, 0.0, 30.0])


if __name__ == "__main__":
    unittest.main()
