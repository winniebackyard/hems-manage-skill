import json
import sqlite3
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]


class SkillStructureTests(unittest.TestCase):
    def test_contains_standard_skill_files(self):
        required = [
            "SKILL.md",
            "agents/openai.yaml",
            "assets/appliance-profiles.seed.json",
            "assets/appliance-profiles.sqlite",
            "references/electrical-concepts.md",
            "references/appliance-taxonomy.md",
            "references/database-schema.md",
            "references/data-sources.md",
            "references/data-contracts.md",
            "references/ingestion.md",
            "references/bill-extraction.md",
            "references/safety-boundaries.md",
            "references/forecasting.md",
            "scripts/forecasting/pv_predict.py",
            "scripts/forecasting/load_predict.py",
            "scripts/forecasting/forecast.py",
            "scripts/forecasting/pv_runtime.py",
            "scripts/forecasting/load_runtime.py",
            "scripts/forecasting/load_model.py",
            "scripts/forecasting/requirements.txt",
            "scripts/forecasting/requirements-training.txt",
            "scripts/billing/audit_bill_summary.py",
            "scripts/ingestion/normalize.py",
            "scripts/planning/robust_engine.py",
            "scripts/planning/plan_identity.py",
            "scripts/planning/robust_plan.py",
            "scripts/planning/scenario_builder.py",
            "scripts/planning/build_request.py",
            "scripts/planning/monitor_engine.py",
            "scripts/planning/monitor_plan.py",
            "scripts/planning/manifest_engine.py",
            "scripts/planning/build_action_manifest.py",
            "scripts/planning/update_action_status.py",
            "scripts/evaluate_skill.py",
            "references/robust-planning.md",
            "references/plan-monitoring.md",
            "references/action-manifests.md",
            "references/quality-evaluation.md",
            "assets/models/PV_model.zip",
            "assets/models/load_model.zip",
            ".github/workflows/test.yml",
            "requirements.txt",
            "requirements-dev.txt",
        ]
        missing = [
            relative for relative in required if not (SKILL_DIR / relative).is_file()
        ]
        self.assertEqual(missing, [])

    def test_skill_frontmatter_uses_standard_name(self):
        content = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(content.startswith("---\nname: hems-manager\n"))
        self.assertIn("description:", content.split("---", 2)[1])

    def test_seed_and_database_cover_common_household_categories(self):
        seed = json.loads(
            (SKILL_DIR / "assets" / "appliance-profiles.seed.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertGreaterEqual(len(seed["appliances"]), 25)
        connection = sqlite3.connect(SKILL_DIR / "assets" / "appliance-profiles.sqlite")
        try:
            appliance_count = connection.execute(
                "SELECT COUNT(*) FROM appliance_types"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(appliance_count, len(seed["appliances"]))

    def test_forecasting_reference_documents_runtime_and_training_limits(self):
        content = (SKILL_DIR / "references" / "forecasting.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("feature_engineering.py", content)
        self.assertIn("user_profile.py", content)
        self.assertIn("运行时推理已自包含", content)
        self.assertIn("168", content)
        self.assertIn("24", content)

    def test_skill_documents_runnable_common_commands(self):
        content = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("appliance_lookup.py refrigerator", content)
        self.assertIn("--active-power-w 180", content)
        self.assertIn("--hours-per-day 2", content)
        self.assertIn(
            "timeseries/validate.py --input examples/timeseries.json", content
        )
        self.assertIn("references/data-contracts.md", content)
        self.assertIn("doctor.py --deep", content)
        self.assertIn("scripts/ingestion/normalize.py", content)
        self.assertIn("scripts/planning/build_request.py", content)
        self.assertIn("scripts/planning/robust_plan.py", content)
        self.assertIn("scripts/planning/build_action_manifest.py", content)
        self.assertIn("scripts/planning/update_action_status.py", content)
        self.assertIn("scripts/planning/monitor_plan.py", content)
        self.assertIn("scripts/evaluate_skill.py", content)


if __name__ == "__main__":
    unittest.main()
