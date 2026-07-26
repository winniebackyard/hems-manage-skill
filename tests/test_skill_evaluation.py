import json
import subprocess
import sys
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from evaluate_skill import evaluate_skill


class SkillEvaluationTests(unittest.TestCase):
    def test_representative_workflows_pass_quality_rubric(self):
        result = evaluate_skill()

        self.assertEqual(result["schema_version"], "hems-skill-evaluation-v1")
        self.assertEqual(result["rubric_status"], "passed")
        self.assertEqual(result["score"], result["max_score"])
        self.assertTrue(result["critical_criteria_passed"])
        self.assertEqual(
            [item["id"] for item in result["criteria"]],
            [
                "data_quality_gate",
                "cumulative_energy_ingestion",
                "robust_plan_evidence",
                "advisory_action_handoff",
                "rolling_monitor_decisions",
                "safety_boundary",
                "source_traceability",
            ],
        )

    def test_cli_outputs_machine_readable_rubric(self):
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "evaluate_skill.py")],
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["rubric_status"], "passed")
        self.assertEqual(result["score"], 14)


if __name__ == "__main__":
    unittest.main()
