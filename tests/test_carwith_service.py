# SPDX-License-Identifier: GPL-3.0-only
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "build/pudding-eu-localization"
SERVICE = "system/system_ext/framework/miui.car.server.jar"


class CarWithServiceTests(unittest.TestCase):
    def test_installer_keeps_app_and_service_in_the_same_selection(self):
        installer = (MODULE / "customize.sh").read_text()
        selection = installer.split("# Extract only the selected payloads.\n", 1)[1]
        selection = selection.split('\nmarker_dir=', 1)[0]
        for enabled in (False, True):
            harness = '''config_enabled() { [ "$1" = CarWith ] && [ "$CARWITH" = true ]; }
extract_dir() { printf '%s\\n' "$1"; }
ui_print() { :; }
'''
            harness += "CARWITH=" + str(enabled).lower() + "\n" + selection + "\n:"
            result = subprocess.run(["sh", "-c", harness], check=True, capture_output=True, text=True)
            expected = ["system/product/app/CarWith", SERVICE] if enabled else []
            self.assertEqual(result.stdout.splitlines(), expected)

    def diagnostic(self, selected, jar_present, service_output, service_exit=0):
        cache = ROOT / ".cache/tmp"
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="carwith-test-", dir=cache) as directory:
            work = Path(directory)
            markers = work / "markers"
            markers.mkdir()
            if selected:
                (markers / "CarWith").touch()
            if jar_present:
                jar = work / SERVICE
                jar.parent.mkdir(parents=True)
                jar.write_bytes(b"fixture")
            harness = (MODULE / "diagnostics.sh").read_text()
            harness += "\nMODDIR=" + shlex.quote(str(work))
            harness += "\nMARKERS=" + shlex.quote(str(markers))
            harness += "\nservice() { printf '%s\\n' " + shlex.quote(service_output)
            harness += "; return " + str(service_exit) + "; }\ndiag_carwith_service\n:"
            return subprocess.run(["sh", "-c", harness], check=True, capture_output=True, text=True).stdout

    def test_registered_service_is_separate_from_payload_presence(self):
        result = self.diagnostic(True, True, "Service MiuiCarService: found")
        self.assertIn("payload.carwith.service=FILES_PRESENT", result)
        self.assertIn("service.MiuiCarService=REGISTERED", result)
        self.assertIn("still requires verification", result)

    def test_missing_service_is_not_reported_healthy_when_jar_exists(self):
        result = self.diagnostic(True, True, "Service MiuiCarService: not found")
        self.assertIn("payload.carwith.service=FILES_PRESENT", result)
        self.assertIn("service.MiuiCarService=MISSING", result)
        self.assertNotIn("REGISTERED", result)

    def test_service_query_failure_and_missing_payload_are_visible(self):
        result = self.diagnostic(True, False, "", 1)
        self.assertIn("payload.carwith.service=MISSING", result)
        self.assertIn("service.MiuiCarService=MISSING", result)

    def test_disabled_carwith_does_not_query_or_report_the_service(self):
        self.assertEqual(self.diagnostic(False, True, "Service MiuiCarService: found"), "")


if __name__ == "__main__":
    unittest.main()
