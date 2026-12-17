import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops import security_backup as guard


class BackupTests(unittest.TestCase):
    def test_all_storage_paths_must_be_encrypted(self):
        for branches, expected in [
            (["crypt"], True), (["crypt", "part"], False), (["part"], False)
        ]:
            lsblk = {"blockdevices": [{"type": "lvm", "children": [{"type": t} for t in branches]}]}
            with patch.object(guard, "run", side_effect=["/dev/mapper/data", json.dumps(lsblk)]):
                self.assertEqual(guard.encrypted("/sites"), expected)
        with patch.object(guard, "run", return_value="overlay"):
            self.assertFalse(guard.encrypted("/sites"))

    def test_local_repository_rejected_before_export(self):
        with patch.dict(os.environ, RESTIC_REPOSITORY="/backups"), patch.object(guard, "run") as call:
            with self.assertRaises(RuntimeError):
                guard.backup("example.invalid")
            call.assert_not_called()

    def test_report_only_reports_verified_snapshot_or_generic_failure(self):
        with patch.object(guard, "backup", return_value="0123abcd"), patch.object(guard, "run") as call:
            guard.run_backup_with_status("example.invalid")
            self.assertEqual(json.loads(call.call_args.args[-1]), {"snapshot": "0123abcd"})

        with patch.object(guard, "backup", side_effect=RuntimeError("test failure")), patch.object(guard, "run") as call:
            with self.assertRaises(RuntimeError):
                guard.run_backup_with_status("example.invalid")
            self.assertEqual(json.loads(call.call_args.args[-1]), {"failed": True})

    def test_export_requires_real_nonempty_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for suffix in ["site_config_backup.json", "database.sql.gz", "private-files.tar", "files.tar"]:
                (root / ("20261217_130000-example-" + suffix)).write_bytes(b"fixture")
            guard.validate_export(root)
            public = root / "20261217_130000-example-files.tar"
            public.write_bytes(b"")
            with self.assertRaises(RuntimeError):
                guard.validate_export(root)
            public.unlink()
            public.symlink_to(root / "20261217_130000-example-private-files.tar")
            with self.assertRaises(RuntimeError):
                guard.validate_export(root)
