import json
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock


SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import doctor  # noqa: E402


class DoctorTests(unittest.TestCase):
    def _database(self, root: Path, *, omit: str | None = None) -> Path:
        path = root / "profiles.sqlite"
        connection = sqlite3.connect(path)
        try:
            for table in doctor.REQUIRED_TABLES:
                if table != omit:
                    connection.execute(f"CREATE TABLE {table} (id INTEGER)")
            connection.commit()
        finally:
            connection.close()
        return path

    def _models(self, root: Path, *, omit: tuple[str, str] | None = None) -> Path:
        models = root / "models"
        models.mkdir()
        for archive_name, required in doctor.MODEL_BUNDLES.items():
            with zipfile.ZipFile(models / archive_name, "w") as archive:
                for member in required:
                    if omit != (archive_name, member):
                        archive.writestr(member, b"not a real model")
        return models

    def test_reports_healthy_core_without_importing_optional_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = self._database(root)
            models = self._models(root)
            with mock.patch.object(
                doctor.importlib.util, "find_spec", return_value=None
            ), mock.patch("builtins.__import__", wraps=__import__) as importer:
                report = doctor.run_doctor(
                    root, database_path=database, models_dir=models
                )

        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["checks"]["sqlite"]["quick_check"], ["ok"])
        self.assertEqual(
            report["checks"]["optional_dependencies"]["status"], "warning"
        )
        imported = {call.args[0] for call in importer.call_args_list if call.args}
        self.assertFalse(imported & set(doctor.OPTIONAL_DEPENDENCIES.values()))

    def test_model_check_reads_metadata_but_not_member_payloads(self):
        with tempfile.TemporaryDirectory() as directory:
            archive_path = Path(directory) / "model.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("model.pkl", b"untrusted serialized bytes")
            with mock.patch.object(zipfile.ZipFile, "open", side_effect=AssertionError):
                result = doctor.check_model_bundle(archive_path, ("model.pkl",))

        self.assertEqual(result["status"], "ok")

    def test_missing_table_and_model_member_fail_core_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = self._database(root, omit="sources")
            missing = doctor.MODEL_BUNDLES["load_model.zip"][0]
            models = self._models(root, omit=("load_model.zip", missing))
            report = doctor.run_doctor(
                root, database_path=database, models_dir=models
            )

        self.assertEqual(report["status"], "error")
        self.assertEqual(report["checks"]["sqlite"]["missing_tables"], ["sources"])
        load = next(
            item
            for item in report["checks"]["model_bundles"]
            if item["archive"] == "load_model.zip"
        )
        self.assertEqual(load["missing_files"], [missing])

    def test_cli_always_emits_json_and_uses_status_for_exit_code(self):
        output = StringIO()
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(output):
            code = doctor.main(["--skill-dir", directory])
        payload = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "error")


if __name__ == "__main__":
    unittest.main()
