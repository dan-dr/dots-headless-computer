"""Verify the offline VM runner's host checks without booting a guest."""

import base64
import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("vm_runner", Path(__file__).parent / "linux/vm.py")
vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vm)


class Acceleration(unittest.TestCase):
    def test_default_still_emulates_both_guests(self):
        x86 = vm.machine_options("amd64", False)
        self.assertEqual(x86, ["-machine", "pc", "-cpu", "max", "-accel", "tcg,tb-size=96"])
        with patch.object(Path, "is_file", return_value=True):
            arm = vm.machine_options("arm64", False)
        self.assertIn("cortex-a72", arm)
        self.assertIn("-bios", arm)
        self.assertEqual(arm[-2:], ["-accel", "tcg,tb-size=96"])

    def test_acceleration_requires_compatible_architectures(self):
        for host, guest in [("aarch64", "amd64"), ("x86_64", "arm64")]:
            with patch.object(vm.platform, "machine", return_value=host), self.assertRaises(SystemExit):
                vm.machine_options(guest, True)

    def test_device_access_checked_before_download(self):
        with (
            patch.object(vm.platform, "machine", return_value="x86_64"),
            patch.object(Path, "is_char_device", return_value=True) as device,
            patch.object(vm.os, "access", return_value=True) as access,
        ):
            expected = ["-machine", "pc", "-cpu", "host", "-accel", "kvm"]
            self.assertEqual(vm.machine_options("amd64", True), expected)
            access.assert_called_once_with("/dev/kvm", os.R_OK | os.W_OK)
            access.return_value = False
            with self.assertRaisesRegex(SystemExit, "No access"):
                vm.machine_options("amd64", True)
            device.return_value = False
            access.return_value = True
            with self.assertRaisesRegex(SystemExit, "No access"):
                vm.machine_options("amd64", True)


class OfflineNetwork(unittest.TestCase):
    def test_disconnected_guest_only_conditions_the_network_wait(self):
        nic, network, option, value = vm.OFFLINE_NETWORK
        self.assertEqual((nic, network, option), ("-nic", "none", "-smbios"))
        prefix = (
            "type=11,value=io.systemd.credential.binary:"
            "systemd.unit-dropin.systemd-networkd-wait-online.service="
        )
        self.assertTrue(value.startswith(prefix))
        self.assertEqual(
            base64.b64decode(value[len(prefix) :], validate=True),
            b"[Unit]\nConditionPathExistsGlob=/sys/class/net/*/device\n",
        )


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
