# SPDX-License-Identifier: GPL-3.0-only
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "build/pudding-eu-localization/wallet-geofence-recovery.sh"


class WalletGeofenceTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / ".cache/tmp"
        cache.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="wallet-geo-test-", dir=cache)
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        (self.work / "module/markers").mkdir(parents=True)
        apk = self.work / "module/system/product/app/MITSMClient/MITSMClient.apk"
        apk.parent.mkdir(parents=True)
        apk.write_bytes(b"fixture")
        (self.work / "module/markers/Wallet").touch()
        (self.work / "module/EU2CN_Config.ini").write_text("Wallet=true\n")
        (self.work / "state").mkdir()

    def run_shell(self, body, extra=""):
        harness = "EU2CN_GEO_LIBRARY_ONLY=1\n. " + shlex.quote(str(SCRIPT)) + "\n"
        harness += "MODULE=" + shlex.quote(str(self.work / "module")) + "\n"
        harness += "STATE=" + shlex.quote(str(self.work / "state")) + "\n"
        harness += '''now=100000
crash=baseline
epoch=99900
boot=test-boot
ready=true
geo_now() { echo "$now"; }
geo_boot() { echo "$boot"; }
geo_uptime() { echo 10000; }
geo_latest() { latest="$crash npa_remote_qdi_drv.c:377:"; }
geo_epoch() { echo "$epoch"; }
geo_ready() { $ready; }
geo_target() { echo '123 456'; }
geo_signal() { echo "$1 $2" >> "$STATE/signals"; }
geo_wait_replacement() { echo 789; }
pm() { echo 'package:com.qualcomm.location uid:10235'; }
'''
        result = subprocess.run(["sh", "-c", harness + extra + body], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        signals = self.work / "state/signals"
        return signals.read_text().splitlines() if signals.exists() else []

    def status(self):
        return (self.work / "state/status").read_text().strip()

    def production_function(self, name):
        body = SCRIPT.read_text().split(name + "() {", 1)[1].split("\n}\n", 1)[0]
        return name + "() {" + body + "\n}\n"

    def test_initial_and_new_boot_only_baseline_existing_history(self):
        self.assertEqual(self.run_shell("geo_check\ncrash=old-history\nboot=next-boot\ngeo_check\n"), [])
        self.assertEqual(self.status(), "watching_new_crashes")

    def test_one_new_crash_restarts_once_and_identical_history_is_ignored(self):
        signals = self.run_shell("geo_check\ncrash=new-crash\ngeo_check\ngeo_check\n")
        self.assertEqual(signals, ["123 456"])
        self.assertEqual(self.status(), "session_restarted_pending_fence_verification")

    def test_settling_and_cooldown_defer_without_consuming_new_event(self):
        signals = self.run_shell('''geo_check
crash=new-crash; epoch=99995
geo_check
[ "$(cat "$STATE/status")" = waiting_for_subsystem ] || exit 1
epoch=99900
geo_check
crash=next-crash; epoch=100001; now=100030
geo_check
[ "$(cat "$STATE/status")" = cooldown ] || exit 1
now=100301
geo_check
''')
        self.assertEqual(signals, ["123 456", "123 456"])

    def test_history_older_than_this_boot_never_restarts(self):
        self.assertEqual(self.run_shell("geo_check\ncrash=old-history\nepoch=80000\ngeo_check\n"), [])
        self.assertEqual(self.status(), "ignored_history_before_current_boot")

    def test_disabled_selection_or_module_blocks_recovery(self):
        for marker in ("disable", "remove"):
            path = self.work / "module" / marker
            path.touch()
            self.assertEqual(self.run_shell("geo_check\ncrash=new-crash\ngeo_check\n"), [])
            path.unlink()
        (self.work / "module/EU2CN_Config.ini").write_text("Wallet=false\n")
        self.assertEqual(self.run_shell("geo_check\n"), [])

    def test_backend_not_ready_waits_without_consuming_event(self):
        signals = self.run_shell("geo_check\ncrash=new-crash\nready=false\ngeo_check\nready=true\ngeo_check\n")
        self.assertEqual(signals, ["123 456"])

    def test_failed_attempt_is_not_replayed_in_a_loop(self):
        signals = self.run_shell("geo_check\ncrash=new-crash\ngeo_check || :\nnow=101000\ngeo_check\n",
                                 "geo_wait_replacement() { return 1; }\n")
        self.assertEqual(signals, ["123 456"])
        self.assertEqual(self.status(), "restart_not_confirmed")

    def test_missing_or_ambiguous_backend_never_sends_signal(self):
        self.assertEqual(self.run_shell("geo_check\ncrash=new-crash\ngeo_check || :\n",
                                        "geo_target() { return 1; }\n"), [])
        self.assertEqual(self.status(), "backend_missing_or_ambiguous")

    def test_pid_reuse_is_rejected_by_real_signal_guard(self):
        # Extract the production guard, so this test runs the actual check.
        start = SCRIPT.read_text().index("geo_signal() {")
        guard = SCRIPT.read_text()[start:].split("\n}\n", 1)[0] + "\n}\n"
        body = guard + '''geo_identity() { echo different-start-token; }
kill() { echo UNSAFE >> "$STATE/signals"; }
geo_signal 123 expected-start-token || :
'''
        self.assertEqual(self.run_shell(body), [])

    def test_running_recovery_lock_prevents_a_second_signal(self):
        signals = self.run_shell('''mkdir "$STATE/recover.lock"
echo $$ > "$STATE/recover.lock/pid"
geo_boot > "$STATE/recover.lock/boot"
geo_pid_start $$ > "$STATE/recover.lock/start"
REASON=test
geo_recover || :
''')
        self.assertEqual(signals, [])
        self.assertEqual(self.status(), "busy")

    def test_reused_lock_pid_is_reclaimed_without_signalling_its_owner(self):
        signals = self.run_shell('''mkdir "$STATE/recover.lock"
echo $$ > "$STATE/recover.lock/pid"
geo_boot > "$STATE/recover.lock/boot"
echo old-start-token > "$STATE/recover.lock/start"
REASON=test
geo_recover
''')
        self.assertEqual(signals, ["123 456"])

    def test_incomplete_lock_is_not_stolen_from_a_live_owner(self):
        signals = self.run_shell('''mkdir "$STATE/recover.lock"
echo $$ > "$STATE/recover.lock/pid"
REASON=test
geo_recover || :
''')
        self.assertEqual(signals, [])
        self.assertEqual(self.status(), "busy")

    def test_previous_boot_lock_is_reclaimed(self):
        signals = self.run_shell('''mkdir "$STATE/recover.lock"
echo $$ > "$STATE/recover.lock/pid"
echo previous-boot > "$STATE/recover.lock/boot"
REASON=test
geo_recover
''')
        self.assertEqual(signals, ["123 456"])

    def test_newest_record_parser_ignores_older_history_reordering(self):
        history = self.work / "history"
        history.write_text("\n_2026-12-05_08-10-00 npa_remote_qdi_drv.c:377:\n_2026-12-03_19-47-01 old\n")
        start = SCRIPT.read_text().index("geo_latest() {")
        func = SCRIPT.read_text()[start:].split("\n}\n", 1)[0] + "\n}\n"
        expected = "_2026-12-05_08-10-00 npa_remote_qdi_drv.c:377:"
        self.run_shell(func + "GEO_HISTORY_FILE=" + shlex.quote(str(history)) + "\ngeo_latest\n[ \"$latest\" = " + shlex.quote(expected) + " ]\n")

    def test_unrelated_crash_is_ignored_without_restarting_location(self):
        self.assertEqual(self.run_shell('''geo_check
geo_latest() { latest='new-crash another_driver.c:377:'; }
geo_check
geo_check
'''), [])
        self.assertEqual(self.status(), "ignored_unrelated_subsystem_crash")

    def test_signature_is_exact_not_just_any_npa_error(self):
        body = '''geo_check
geo_latest() { latest='new-crash npa_remote_qdi_drv.c:400:'; }
geo_check
geo_latest() { latest='another-crash npa_remote_qdi_drv.c:377:.'; }
geo_check
'''
        self.assertEqual(self.run_shell(body), ["123 456"])

    def test_v1_state_migration_baselines_without_restart_and_keeps_cooldown(self):
        signals = self.run_shell('''geo_boot > "$STATE/boot_id"
echo v1-hash > "$STATE/crash_token"
echo 99999 > "$STATE/last_attempt"
geo_check
[ -s "$STATE/crash_record" ] || exit 1
[ "$(cat "$STATE/last_attempt")" = 99999 ] || exit 1
''')
        self.assertEqual(signals, [])
        self.assertEqual(self.status(), "watching_new_crashes")

    def test_empty_history_does_not_erase_marker_or_replay_old_event(self):
        signals = self.run_shell('''geo_check
geo_latest() { latest=; }
geo_check
[ "$(cat "$STATE/status")" = waiting_for_crash_history ] || exit 1
geo_latest() { latest="$crash npa_remote_qdi_drv.c:377:"; }
geo_check
''')
        self.assertEqual(signals, [])
        self.assertEqual(self.status(), "watching_new_crashes")

    def test_unreadable_history_waits_without_erasing_marker(self):
        signals = self.run_shell('''geo_check
before=$(cat "$STATE/crash_record")
geo_latest() { latest=; return 1; }
geo_check
[ "$(cat "$STATE/crash_record")" = "$before" ] || exit 1
''')
        self.assertEqual(signals, [])
        self.assertEqual(self.status(), "waiting_for_crash_history")

    def test_unchanged_production_path_works_without_external_commands(self):
        history = self.work / "history"
        history.write_text("\n_2026-12-05_08-10-00 npa_remote_qdi_drv.c:377:\n")
        extra = self.production_function("geo_latest") + "GEO_BOOT_ID=test-boot\nGEO_HISTORY_FILE=" + shlex.quote(str(history)) + "\n"
        self.assertEqual(self.run_shell("geo_check\nPATH=/does-not-exist\ngeo_check\n", extra), [])

    def test_wallet_config_preserves_last_key_whitespace_and_crlf(self):
        config = self.work / "module/EU2CN_Config.ini"
        config.write_bytes(b"# Wallet=false\r\nWallet=false\r\n  Wallet \t= TRUE \r\n")
        self.assertEqual(self.run_shell("geo_check\ncrash=new-crash\ngeo_check\n"), ["123 456"])
        (self.work / "state/signals").unlink()
        config.write_bytes(b"Wallet=true\r\nWallet=false")
        self.assertEqual(self.run_shell("geo_check\ncrash=new-crash\ngeo_check\n"), [])

    def test_adsp_discovered_by_name_and_must_be_running(self):
        node = self.work / "remoteproc/remoteproc7"
        node.mkdir(parents=True)
        (node / "name").write_text("3000000.remoteproc-adsp\n")
        state = node / "state"
        extra = self.production_function("geo_adsp_ready") + "GEO_REMOTEPROC_ROOT=" + shlex.quote(str(node.parent)) + "\n"
        state.write_text("running\n")
        self.run_shell("geo_adsp_ready\n", extra)
        state.write_text("offline\n")
        self.run_shell("if geo_adsp_ready; then exit 1; fi\n", extra)
        (node / "name").write_text("32300000.remoteproc-cdsp\n")
        self.run_shell("if geo_adsp_ready; then exit 1; fi\n", extra)

    def test_event_marker_write_failure_prevents_recovery(self):
        self.assertEqual(self.run_shell('''geo_check
geo_record() { return 1; }
crash=new-crash
geo_check || :
'''), [])

    def test_matching_record_is_not_hidden_by_a_later_unrelated_fault(self):
        history = self.work / "history"
        history.write_text("_2026-12-03_19-47-01 npa_remote_qdi_drv.c:377:\n")
        extra = self.production_function("geo_latest") + "GEO_HISTORY_FILE=" + shlex.quote(str(history)) + "\n"
        signals = self.run_shell('''geo_check
printf '%s\\n' '_2026-12-05_08-10-02 another_driver.c:100:' '_2026-12-05_08-10-00 npa_remote_qdi_drv.c:377:' > "$GEO_HISTORY_FILE"
geo_check
geo_check
''', extra)
        self.assertEqual(signals, ["123 456"])

    def test_first_matching_fault_after_unrelated_baseline_is_not_skipped(self):
        history = self.work / "history"
        history.write_text("_2026-12-03_19-47-01 another_driver.c:100:\n")
        extra = self.production_function("geo_latest") + "GEO_HISTORY_FILE=" + shlex.quote(str(history)) + "\n"
        self.assertEqual(self.run_shell('''geo_check
printf '%s\\n' '_2026-12-05_08-10-00 npa_remote_qdi_drv.c:377:' > "$GEO_HISTORY_FILE"
geo_check
''', extra), ["123 456"])

    def test_rotation_to_unrelated_history_and_back_does_not_replay(self):
        history = self.work / "history"
        history.write_text("_2026-12-03_19-47-01 npa_remote_qdi_drv.c:377:\n")
        extra = self.production_function("geo_latest") + "GEO_HISTORY_FILE=" + shlex.quote(str(history)) + "\n"
        self.assertEqual(self.run_shell('''geo_check
printf '%s\\n' '_2026-12-05_08-10-00 another_driver.c:100:' > "$GEO_HISTORY_FILE"
geo_check
printf '%s\\n' '_2026-12-03_19-47-01 npa_remote_qdi_drv.c:377:' > "$GEO_HISTORY_FILE"
geo_check
''', extra), [])


if __name__ == "__main__":
    unittest.main()
