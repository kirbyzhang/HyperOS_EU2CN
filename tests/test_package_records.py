# SPDX-License-Identifier: GPL-3.0-only
from pathlib import Path
import hashlib
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "build/pudding-eu-localization/package-records.sh"
COMPAT = "local.pudding.weathercompat"
RELATIVE = "system/product/app/PuddingEUCompatibility/PuddingEUCompatibility.apk"
KEY = "PuddingEUCompatibility-16--1116072480"


class PackageCacheUpgradeTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / ".cache/tmp"
        cache.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="factory-cache-upgrade-", dir=cache)
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        for directory in ["module", "previous", "adb", "cache/current", "bin", "app-data"]:
            (self.work / directory).mkdir(parents=True)
        self.data = self.work / "app-data/preferences"
        self.data.write_bytes(b"user preferences must survive")
        self.user_cache = self.work / "cache/current/base.apk-16-user-update"
        self.user_cache.write_bytes(b"user APK parse cache")

    def run_transition(self, package=COMPAT, relative=RELATIVE, key=KEY,
                       action="install", selected=True, same_payload=False):
        payload = b"new embedded compatibility APK"
        old_payload = payload if same_payload else b"old embedded compatibility APK"
        for label, content in [("module", payload), ("previous", old_payload)]:
            if label == "module" and not selected:
                continue
            path = self.work / label / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        digest = hashlib.sha256(payload).hexdigest()
        row = f"{package}|{relative}|{digest}|31802|{key}|{package.encode('utf-16le').hex()}\n"
        (self.work / "module/cache-targets.tsv").write_text(row)
        factory = self.work / "cache/current" / key
        factory.write_bytes(b"factory parse data:" + package.encode("utf-16le"))
        scripts = {
            "getprop": "echo 1\n",
            "pm": 'echo "$*" >> "$CACHE_TEST_WORK/pm-calls"\n'
                  'if [ "$1" = path ]; then echo "package:/data/app/user-update/$2/base.apk"; else exit 1; fi\n',
            "dumpsys": "echo '    versionCode=31802 minSdk=28 targetSdk=35'\n",
        }
        for name, body in scripts.items():
            path = self.work / "bin" / name
            # The workspace is CIFS; invoke mock tools through an interpreter
            # entrypoint with its executable bit fixed by the mounted share.
            path.write_text("#!/bin/sh\n" + body)
            path.chmod(0o755)
        env = dict(os.environ, PATH=str(self.work / "bin") + os.pathsep + os.environ["PATH"],
                   CACHE_TEST_WORK=str(self.work), PUDDING_STATE_LOCKED="1",
                   PUDDING_PACKAGE_CACHE=str(self.work / "cache"))
        result = subprocess.run(["sh", str(SCRIPT), action, str(self.work / "module"),
                                 str(self.work / "adb"), str(self.work / "previous")],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(self.data.read_bytes(), b"user preferences must survive")
        self.assertEqual(self.user_cache.read_bytes(), b"user APK parse cache")
        self.assertTrue(all(line.startswith("path ") for line in (self.work / "pm-calls").read_text().splitlines()))
        return factory, result.stdout

    def test_compat_upgrade_invalidates_only_verified_factory_cache_with_user_update(self):
        factory, output = self.run_transition()
        self.assertFalse(factory.exists())
        self.assertIn("PRESERVED_USER_UPDATE_FACTORY_CACHE_REFRESH", output)
        backups = list((self.work / "adb/pudding-package-cache-backups").glob("transition-*/manifest.txt"))
        self.assertEqual(len(backups), 1)
        self.assertIn(str(factory), backups[0].read_text())
        self.assertIn(COMPAT, (self.work / "module/cache-pending.tsv").read_text())

    def test_other_apps_user_updates_keep_their_factory_cache(self):
        factory, output = self.run_transition(package="com.miui.tsmclient",
            relative="system/product/app/MITSMClient/MITSMClient.apk", key="MITSMClient-16-example")
        self.assertTrue(factory.exists())
        self.assertNotIn("FACTORY_CACHE_REFRESH", output)

    def test_unselected_compatibility_does_not_opt_in_to_factory_refresh(self):
        factory, output = self.run_transition(selected=False)
        self.assertTrue(factory.exists())

    def test_unchanged_compat_payload_does_not_invalidate_again(self):
        factory, output = self.run_transition(same_payload=True)
        self.assertTrue(factory.exists())

    def test_restore_keeps_active_user_update_and_its_factory_cache(self):
        factory, output = self.run_transition(action="restore")
        self.assertTrue(factory.exists())

    def test_compatibility_refresh_does_not_accept_an_arbitrary_cache_key(self):
        factory, output = self.run_transition(key="base.apk-16-user-style")
        self.assertTrue(factory.exists())


if __name__ == "__main__":
    unittest.main()
