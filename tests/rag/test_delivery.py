import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts.build_delivery import REQUIRED, build_bundle, permitted, verify_bundle


class DeliveryTests(unittest.TestCase):
    def test_runtime_bundle_excludes_local_data_and_verifies_checksums(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in REQUIRED | {".env", ".tmp/private.wav", "meeting_rag/cache.sqlite3", "frontend/dist/assets/index.js"}:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture", encoding="utf-8")
            tracked_files = {name for name in REQUIRED if not name.startswith("deploy/observability/")}
            tracked = "\0".join(tracked_files | {".env", ".tmp/private.wav", "meeting_rag/cache.sqlite3"}).encode("utf-8")
            with patch("scripts.build_delivery.subprocess.check_output", return_value=tracked):
                archive = build_bundle(root, root / "delivery", "sample")
            manifest = verify_bundle(archive)
            with zipfile.ZipFile(archive) as bundle:
                self.assertTrue(REQUIRED <= set(bundle.namelist()))
                self.assertNotIn(".env", bundle.namelist())
                self.assertNotIn(".tmp/private.wav", bundle.namelist())
                self.assertNotIn("meeting_rag/cache.sqlite3", bundle.namelist())
            self.assertEqual(manifest["revision"], "sample")
            archive.with_suffix(".zip.sha256").write_text("wrong", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "archive checksum mismatch"):
                verify_bundle(archive)

    def test_unsafe_or_private_paths_are_not_runtime_members(self):
        for name in ("../../.env.example", "frontend/dist/.env", "deploy/.credentials.yaml", "deploy/observability/private.json",
                     "meeting_rag/cache.sqlite3", "frontend/dist/audio.wav", "C:/secrets.py"):
            self.assertFalse(permitted(name), name)
        for name in (
            "deploy/observability/grafana-dashboard.json",
            "deploy/observability/provisioning/datasources/prometheus.yml",
            "deploy/observability/provisioning/dashboards/conferenceassistant.yml",
        ):
            self.assertTrue(permitted(name), name)


if __name__ == "__main__":
    unittest.main()
