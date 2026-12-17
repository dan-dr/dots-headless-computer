"""Verify the offline VM runner's host checks without booting a guest."""

import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("vm_runner", Path(__file__).parent / "linux/vm.py")
vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vm)


class ImageStorage(unittest.TestCase):
    def test_prefers_disk_and_respects_explicit_temp_directory(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(Path, "is_dir", return_value=True),
            patch.object(vm.os, "access", return_value=True),
            patch.object(vm.shutil, "disk_usage") as usage,
        ):
            usage.return_value.free = 2 * 1024**3
            self.assertEqual(vm.image_directory(), Path("/var/tmp").resolve())
            os.environ["TMPDIR"] = "/custom image directory"
            self.assertEqual(vm.image_directory(), Path(os.environ["TMPDIR"]).resolve())
            usage.return_value.free -= 1
            with self.assertRaisesRegex(SystemExit, "2 GiB"):
                vm.image_directory()

    def test_rejects_unwritable_location_before_download(self):
        with (
            patch.dict(os.environ, {"TMPDIR": "."}),
            patch.object(vm.os, "access", return_value=False),
            patch.object(vm.shutil, "disk_usage") as usage,
            self.assertRaisesRegex(SystemExit, "writable disk"),
        ):
            vm.image_directory()
        usage.assert_not_called()
