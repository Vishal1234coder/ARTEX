"""Offline Round-8 tests: NAT64 shim, finite-value sweep, detach/wait,
verify-backup, hourly soak, relay drift check.

Contract: relay/phone_relay.py _nat64_getaddrinfo synthesis+fallback;
jarvis-ctl min_disk_free_gb finite validation; jarvis-cloud
parse_colab_balance exponent/negative/finite handling; cmd_dispatch
--detach (child spawn, quota guard first) + cmd_wait polling;
verify_backup_archive/cmd_verify_backup (manifest+sha256+member scan);
jobs/soak.py compiles wrapped; phone/jarvis-soak.sh throttles to hourly;
phone/phone-doctor.sh relay drift WARN/PASS lines. Fully offline: all
Daytona/Colab/subprocess edges are mocked or faked.
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
CTL_PATH = BASE / "daytona" / "bin" / "jarvis-ctl"
CLOUD_PATH = BASE / "bin" / "jarvis-cloud"
RELAY_PATH = BASE / "relay" / "phone_relay.py"
SOAK_SCRIPT = BASE / "phone" / "jarvis-soak.sh"
SOAK_JOB = BASE / "jobs" / "soak.py"
PHONE_DOCTOR = BASE / "phone" / "phone-doctor.sh"
_ORIG_HOME = Path.home()

CTL_ENV_KEYS = ("JARVIS_HOME", "XDG_CONFIG_HOME", "JARVIS_COLAB_BIN", "JARVIS_VAULTED")
CLOUD_ENV_KEYS = CTL_ENV_KEYS + ("HOME", "JARVIS_MIN_BALANCE_CU")


def _fresh_home(prefix=".jarvis-autonomy-r8-"):
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(_ORIG_HOME)))


def _load_module(path, tag):
    name = "%s_%s" % (tag, uuid.uuid4().hex[:12])
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _restore_env(saved):
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


# ---------------- NAT64 shim ----------------

class TestNat64ShimRound8(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # phone_relay imports websocket-client, absent in plain Termux
        # python; stub it (only ABNF constants are touched at import).
        try:
            import websocket  # noqa: F401
        except Exception:
            ws = types.ModuleType("websocket")

            class _ABNF:
                OPCODE_BINARY = 2
                OPCODE_TEXT = 1
                OPCODE_CONT = 0
                OPCODE_CLOSE = 8

            ws.ABNF = _ABNF
            ws.create_connection = lambda *a, **k: None
            sys.modules["websocket"] = ws
        cls.relay = _load_module(RELAY_PATH, "phone_relay_r8")

    def setUp(self):
        self._saved_real = self.relay._real_getaddrinfo
        self._saved_gai = socket.getaddrinfo

    def tearDown(self):
        self.relay._real_getaddrinfo = self._saved_real
        socket.getaddrinfo = self._saved_gai

    def _fake(self, results):
        def _gai(host, port, family=0, type=0, proto=0, flags=0):
            return list(results)
        return _gai

    def test_a_only_synthesizes_nat64_first_with_fallback(self):
        a = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        self.relay._real_getaddrinfo = self._fake([a])
        out = self.relay._nat64_getaddrinfo("example.com", 443)
        self.assertEqual(out[0][0], socket.AF_INET6)
        self.assertEqual(out[0][4], ("64:ff9b::5db8:d822", 443, 0, 0))
        self.assertEqual(out[0][1:4], a[1:4], "type/proto/canon must be preserved")
        self.assertEqual(out[1:], [a], "original A records must remain as fallback")

    def test_existing_aaaa_unchanged(self):
        both = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700:4700::1111", 443, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 443))]
        self.relay._real_getaddrinfo = self._fake(both)
        self.assertEqual(self.relay._nat64_getaddrinfo("example.com", 443), both)

    def test_explicit_family_unchanged(self):
        a = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 53))
        self.relay._real_getaddrinfo = self._fake([a])
        self.assertEqual(
            self.relay._nat64_getaddrinfo("h", 53, family=socket.AF_INET), [a])
        v6 = (socket.AF_INET6, socket.SOCK_DGRAM, 17, "", ("64:ff9b::102:304", 53, 0, 0))
        self.relay._real_getaddrinfo = self._fake([v6])
        self.assertEqual(
            self.relay._nat64_getaddrinfo("h", 53, family=socket.AF_INET6), [v6])

    def test_malformed_a_skipped_valid_kept(self):
        bad = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("999.1.1.1", 80)),
               (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3", 80)),
               (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("10.0.0.1", 53))]
        self.relay._real_getaddrinfo = self._fake(bad)
        out = self.relay._nat64_getaddrinfo("h", 80)
        synth = [r for r in out if r[0] == socket.AF_INET6]
        self.assertEqual(len(synth), 1, "out=%r" % (out,))
        self.assertEqual(synth[0][4][0], "64:ff9b::a00:1")
        self.assertEqual(synth[0][1:3], (socket.SOCK_DGRAM, 17))
        self.assertEqual(out[1:], bad, "fallback keeps every original entry")

    def test_real_lookup_failure_propagates(self):
        def _boom(host, port, family=0, type=0, proto=0, flags=0):
            raise socket.gaierror("nope")
        self.relay._real_getaddrinfo = _boom
        with self.assertRaises(socket.gaierror):
            self.relay._nat64_getaddrinfo("h", 80)

    def test_install_swaps_socket_getaddrinfo(self):
        orig = socket.getaddrinfo
        try:
            self.relay._install_nat64_getaddrinfo()
            self.assertIs(socket.getaddrinfo, self.relay._nat64_getaddrinfo)
        finally:
            socket.getaddrinfo = orig


# ---------------- ctl finite validation ----------------

class _CtlRound8TestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in CTL_ENV_KEYS}
        cls.home = _fresh_home()
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)
        _restore_env(cls._saved_env)


class TestFiniteValidationRound8(_CtlRound8TestCase):
    def test_session_lost_grace_helper(self):
        self.require = lambda *n: [self.assertTrue(hasattr(self.ctl, x)) for x in n]
        self.require("_session_lost_grace_active")
        now = 1700000000
        young = {"started_epoch": now - 10}
        self.assertTrue(self.ctl._session_lost_grace_active(young, now))
        old = {"started_epoch": now - 3600, "updated_epoch": now - 3600}
        self.assertFalse(self.ctl._session_lost_grace_active(old, now))
        self.assertFalse(self.ctl._session_lost_grace_active({}, now))
        self.assertFalse(self.ctl._session_lost_grace_active({"started_epoch": now + 60}, now))
        iso_young = {"started_at": "2023-11-14T22:13:10Z"}  # now-10 approx
        self.assertTrue(self.ctl._session_lost_grace_active(iso_young, now + 10))
    def _write_config_text(self, text):
        cfg_path = Path(self.ctl.CONFIG_PATH)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(text, encoding="utf-8")

    def test_min_disk_nonfinite_falls_back_to_default(self):
        for token in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(token=token):
                self._write_config_text('{"min_disk_free_gb": %s}' % token)
                cfg = self.ctl.load_config()
                self.assertEqual(cfg.get("min_disk_free_gb"),
                                 self.ctl.DEFAULT_CONFIG["min_disk_free_gb"])
                errs = cfg.get("_config_errors") or []
                self.assertTrue(any("min_disk_free_gb" in str(e) for e in errs),
                                "errors=%r" % (errs,))


# ---------------- cloud harness ----------------

class _CloudRound8TestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in CLOUD_ENV_KEYS}
        cls.home = _fresh_home(".jarvis-cloud-r8-")
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ["JARVIS_VAULTED"] = "1"
        os.environ.pop("JARVIS_MIN_BALANCE_CU", None)
        try:
            cls.cloud = _load_module(CLOUD_PATH, "jarvis_cloud_r8")
        except Exception:
            shutil.rmtree(cls.home, ignore_errors=True)
            _restore_env(cls._saved_env)
            raise

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)
        if hasattr(cls, "_saved_env"):
            _restore_env(cls._saved_env)

    def require_cloud(self, *names):
        for name in names:
            self.assertTrue(hasattr(self.cloud, name),
                            "jarvis-cloud missing %r (R8 contract)" % name)


class TestParseBalanceRevisionRound8(_CloudRound8TestCase):
    def test_exponent_negative_and_overflow(self):
        self.require_cloud("parse_colab_balance")
        cases = [
            ("balance: 1e3 CU", 1000.0),
            ("balance: 2.5e2 CU", 250.0),
            ("balance: -2.5 CU", -2.5),
            ("BALANCE 12", 12.0),
            ("balance: 1e999 CU", None),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.cloud.parse_colab_balance(text), expected,
                                 "parse_colab_balance(%r)" % (text,))


class TestDetachWaitRound8(_CloudRound8TestCase):
    def _script_args(self, **over):
        script = self.home / "job_r8.py"
        script.write_text("print('hi')\n", encoding="utf-8")
        args = types.SimpleNamespace(
            script=str(script), workload="cpu", job_id=None, resume=False,
            simulate_drop=False, no_relay=False, detach=True)
        for k, v in over.items():
            setattr(args, k, v)
        return args

    def test_detach_spawns_child_and_exits_zero(self):
        self.require_cloud("cmd_dispatch", "_detach_dispatch")
        popen_calls = []

        def fake_popen(argv, **kwargs):
            popen_calls.append((list(argv), kwargs))
            return types.SimpleNamespace(pid=4242)

        find_calls = []

        def fake_find(*a, **k):
            find_calls.append((a, k))
            return ({"id": "sid"}, "proxy", 1)

        buf = io.StringIO()
        with mock.patch.object(self.cloud.subprocess, "Popen", side_effect=fake_popen), \
                mock.patch.object(self.cloud, "find_or_create_daytona", side_effect=fake_find):
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(SystemExit) as cm:
                    self.cloud.cmd_dispatch(self._script_args())
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(find_calls, [], "parent detach must not call Daytona")
        self.assertEqual(len(popen_calls), 1)
        argv, kwargs = popen_calls[0]
        self.assertIn("dispatch", argv)
        self.assertIn("--job-id", argv)
        self.assertFalse(any(a == "--detach" for a in argv),
                         "child must run a normal (non-detach) dispatch: %r" % (argv,))
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload.get("detached"))
        self.assertEqual(payload.get("pid"), 4242)
        jid = payload.get("job_id")
        self.assertTrue(str(jid).startswith("job-"), "payload=%r" % (payload,))
        self.assertIn(jid, argv)
        self.assertTrue(Path(payload.get("log_path")).is_file())
        self.assertTrue(kwargs.get("start_new_session"))

    def test_detach_invalid_job_id_refused_before_spawn(self):
        self.require_cloud("cmd_dispatch")
        with mock.patch.object(self.cloud.subprocess, "Popen") as popen:
            with self.assertRaises(SystemExit):
                self.cloud.cmd_dispatch(self._script_args(job_id="../evil"))
            popen.assert_not_called()

    def _run_wait(self, exec_side_effects, **arg_over):
        self.require_cloud("cmd_wait", "find_or_create_daytona", "exec_daytona")
        args = types.SimpleNamespace(job_id="job-w8", timeout=60, interval=5)
        for k, v in arg_over.items():
            setattr(args, k, v)
        results = list(exec_side_effects)

        def fake_exec(proxy, sid, cmd, timeout=60, **kwargs):
            return results.pop(0) if results else results[-1]

        buf = io.StringIO()
        exit_code = None
        with mock.patch.object(self.cloud, "find_or_create_daytona",
                               return_value=({"id": "sid-r8"}, "proxy-r8", 0)), \
                mock.patch.object(self.cloud, "exec_daytona", side_effect=fake_exec), \
                mock.patch.object(self.cloud.time, "sleep", lambda _s: None):
            with contextlib.redirect_stdout(buf):
                try:
                    self.cloud.cmd_wait(args)
                except SystemExit as exc:
                    exit_code = exc.code
        return exit_code, buf.getvalue()

    def test_wait_polls_until_completed(self):
        r1 = {"result": json.dumps({"job_id": "job-w8", "status": "running"}), "exitCode": 0}
        r2 = {"result": json.dumps({"job_id": "job-w8", "status": "completed"}), "exitCode": 0}
        code, out = self._run_wait([r1, r2])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data.get("status"), "completed")
        self.assertEqual(data.get("polls"), 2)
        self.assertFalse(data.get("timed_out"))

    def test_wait_timeout_exits_one(self):
        running = {"result": json.dumps({"job_id": "job-w8", "status": "running"}), "exitCode": 0}
        code, out = self._run_wait([running], timeout=0)
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertTrue(data.get("timed_out"))
        self.assertEqual(data.get("status"), "running")

    def test_wait_failed_then_completed_recovers(self):
        # Watchdog-written intermediate failed/session_lost (later overwritten
        # by the dispatch's final write) must not end the wait early.
        r1 = {"result": json.dumps({"job_id": "job-w8", "status": "failed",
                                    "failure_class": "session_lost"}), "exitCode": 0}
        r2 = {"result": json.dumps({"job_id": "job-w8", "status": "completed"}), "exitCode": 0}
        code, out = self._run_wait([r1, r2])
        self.assertEqual(code, 0, "out=%r" % (out,))
        self.assertEqual(json.loads(out).get("status"), "completed")

    def test_wait_failed_twice_confirmed_exits_one(self):
        r1 = {"result": json.dumps({"job_id": "job-w8", "status": "failed"}), "exitCode": 0}
        code, out = self._run_wait([r1, dict(r1)])
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data.get("status"), "failed")
        self.assertEqual(data.get("polls"), 2)
        self.assertFalse(data.get("timed_out"))

    def test_wait_invalid_job_id_refused(self):
        self.require_cloud("cmd_wait")
        find_calls = []
        buf = io.StringIO()
        with mock.patch.object(self.cloud, "find_or_create_daytona",
                               side_effect=lambda *a, **k: find_calls.append(1)):
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(SystemExit) as cm:
                    self.cloud.cmd_wait(types.SimpleNamespace(job_id="../x", timeout=5, interval=1))
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(find_calls, [])


class TestVerifyBackupRound8(_CloudRound8TestCase):
    def _make_backup(self, td, members=("hello.txt",), corrupt_sha=False):
        for name in members:
            p = td / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("data for %s\n" % name, encoding="utf-8")
        archive = td / "jarvis-backup-test.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            for name in members:
                tf.add(td / name, arcname=name)
        sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        manifest = {"tag": "test", "archive": archive.name,
                    "sha256": "0" * 64 if corrupt_sha else sha,
                    "bytes": archive.stat().st_size, "secrets_included": False}
        (td / "jarvis-backup-test.manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return archive

    def test_verify_ok(self):
        self.require_cloud("verify_backup_archive", "cmd_verify_backup")
        with tempfile.TemporaryDirectory(dir=str(self.home)) as td:
            archive = self._make_backup(Path(td))
            result = self.cloud.verify_backup_archive(str(archive))
            self.assertTrue(result.get("ok"), "result=%r" % (result,))
            self.assertEqual(result.get("members"), 1)
            self.assertFalse(result.get("secrets_included"))
            self.assertEqual(result.get("sha256_expected"), result.get("sha256_actual"))

    def test_verify_sha_mismatch_fails(self):
        self.require_cloud("verify_backup_archive")
        with tempfile.TemporaryDirectory(dir=str(self.home)) as td:
            archive = self._make_backup(Path(td), corrupt_sha=True)
            result = self.cloud.verify_backup_archive(str(archive))
            self.assertFalse(result.get("ok"), "result=%r" % (result,))
            self.assertTrue(any("sha256 mismatch" in e for e in result.get("errors") or []))

    def test_verify_missing_manifest_and_secret_member_fail(self):
        self.require_cloud("verify_backup_archive")
        with tempfile.TemporaryDirectory(dir=str(self.home)) as td:
            td = Path(td)
            archive = self._make_backup(td)
            (td / "jarvis-backup-test.manifest.json").unlink()
            result = self.cloud.verify_backup_archive(str(archive))
            self.assertFalse(result.get("ok"))
            self.assertTrue(any("manifest missing" in e for e in result.get("errors") or []))
        with tempfile.TemporaryDirectory(dir=str(self.home)) as td:
            td = Path(td)
            archive = self._make_backup(td, members=("token",))
            result = self.cloud.verify_backup_archive(str(archive))
            self.assertFalse(result.get("ok"), "result=%r" % (result,))
            self.assertTrue(result.get("secrets_included"))

    def test_cmd_verify_backup_latest_resolution(self):
        self.require_cloud("cmd_verify_backup", "verify_backup_archive")
        with tempfile.TemporaryDirectory(dir=str(self.home)) as td:
            td = Path(td)
            archive = self._make_backup(td)
            (td / "LATEST").write_text(archive.name + "\n", encoding="utf-8")
            buf = io.StringIO()
            with mock.patch.object(self.cloud, "BACKUPS_DIR", td):
                with contextlib.redirect_stdout(buf):
                    with self.assertRaises(SystemExit) as cm:
                        self.cloud.cmd_verify_backup(types.SimpleNamespace(archive="latest"))
            self.assertEqual(cm.exception.code, 0)
            data = json.loads(buf.getvalue())
            self.assertTrue(data.get("ok"))


class TestSoakAndDriftRound8(_CloudRound8TestCase):
    def test_soak_job_compiles_raw_and_wrapped(self):
        self.require_cloud("_wrap_script_with_checkpoint")
        text = SOAK_JOB.read_text(encoding="utf-8")
        compile(text, str(SOAK_JOB), "exec")
        wrapped = self.cloud._wrap_script_with_checkpoint(text, "soak-r8", {})
        compile(wrapped, "<jarvis-wrapped-soak>", "exec")
        self.assertIn("SOAK_OK", wrapped)

    def _run_soak(self, work):
        marker = work / "calls.txt"
        fake = work / "fake-jarvis-cloud"
        fake.write_text(
            "#!%s\nimport sys\nopen(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            % (sys.executable, str(marker)), encoding="utf-8")
        fake.chmod(0o755)
        env = dict(os.environ)
        env.update({
            "HOME": str(work),
            "JARVIS_CLOUD_BIN": str(fake),
            "SOAK_SCRIPT": str(SOAK_JOB),
            "JARVIS_SOAK_STAMP": str(work / "stamp.epoch"),
            "JARVIS_SOAK_LOG": str(work / "soak.log"),
            "JARVIS_SOAK_INTERVAL_SEC": "3600",
        })
        return subprocess.run(["bash", str(SOAK_SCRIPT)], env=env,
                              capture_output=True, text=True, timeout=60), marker

    @unittest.skipUnless(shutil.which("bash"), "bash required")
    def test_soak_throttles_to_hourly(self):
        work = Path(tempfile.mkdtemp(prefix=".jarvis-soak-r8-", dir=str(self.home)))
        try:
            proc1, marker = self._run_soak(work)
            self.assertEqual(proc1.returncode, 0, "out=%r err=%r" % (proc1.stdout, proc1.stderr))
            self.assertTrue(marker.is_file())
            self.assertEqual(len(marker.read_text(encoding="utf-8").splitlines()), 1)
            self.assertIn("--job-id", marker.read_text(encoding="utf-8"))
            proc2, marker = self._run_soak(work)
            self.assertEqual(proc2.returncode, 0)
            self.assertEqual(len(marker.read_text(encoding="utf-8").splitlines()), 1,
                             "second run within the hour must be throttled")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    @unittest.skipUnless(shutil.which("bash"), "bash required")
    def test_phone_doctor_relay_drift_lines(self):
        work = Path(tempfile.mkdtemp(prefix=".jarvis-doctor-r8-", dir=str(self.home)))
        try:
            repo_copy = work / "repo_relay.py"
            deployed = work / "deployed_relay.py"
            repo_copy.write_text("# relay agent v1\n", encoding="utf-8")
            deployed.write_text("# relay agent v2 (drifted)\n", encoding="utf-8")
            env = dict(os.environ)
            env.update({
                "HOME": str(work),
                "SU_BIN": "/bin/false",
                "REPO_RELAY_FILE": str(repo_copy),
                "DEPLOYED_RELAY_FILE": str(deployed),
            })
            proc = subprocess.run(["bash", str(PHONE_DOCTOR)], env=env,
                                  capture_output=True, text=True, timeout=60)
            out = proc.stdout + proc.stderr
            self.assertIn("WARN relay: deployed phone_relay.py differs from repo copy", out)
            deployed.write_text(repo_copy.read_text(encoding="utf-8"), encoding="utf-8")
            proc = subprocess.run(["bash", str(PHONE_DOCTOR)], env=env,
                                  capture_output=True, text=True, timeout=60)
            out = proc.stdout + proc.stderr
            self.assertIn("PASS relay: deployed phone_relay.py matches repo copy", out)
        finally:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
