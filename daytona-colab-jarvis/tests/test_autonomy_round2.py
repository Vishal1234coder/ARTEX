"""Offline Round-2 autonomy tests for jarvis-ctl (autonomy-plan.md, Round 2 / C2).

Fully offline: no Daytona, Colab, or network. Each TestCase class gets a
fresh JARVIS_HOME under $HOME (never the system temp dir). JARVIS_HOME,
XDG_CONFIG_HOME (= the same fresh home) and JARVIS_COLAB_BIN=/bin/false are
set BEFORE loading daytona/bin/jarvis-ctl via SourceFileLoader, and are kept
set for the duration of the class (colab_auth_state reads XDG_CONFIG_HOME at
call time); the original env is restored and the home removed in
tearDownClass. Auth-ready classes get fake keyring files under
XDG_CONFIG_HOME/colab-cli/ so colab_auth_state() returns oauth2 ready.
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
CTL_PATH = BASE / "daytona" / "bin" / "jarvis-ctl"
CONFIG_JSON_PATH = BASE / "daytona" / "config" / "jarvis-config.json"

ENV_KEYS = (
    "JARVIS_HOME",
    "XDG_CONFIG_HOME",
    "JARVIS_COLAB_BIN",
    "JARVIS_DEADMAN_PING_URL",
    "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)

SECRET_ENV_KEYS = (
    "JARVIS_DEADMAN_PING_URL",
    "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)


def _fresh_home():
    """Fresh directory under $HOME (never the system temp dir)."""
    return Path(tempfile.mkdtemp(prefix=".jarvis-autonomy-r2-", dir=str(Path.home())))


def _load_ctl(home):
    """Load jarvis-ctl; caller must set JARVIS_HOME/XDG_COLAB_BIN env first."""
    name = "jarvis_ctl_r2_" + uuid.uuid4().hex[:12]
    loader = importlib.machinery.SourceFileLoader(name, str(CTL_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _make_auth_ready(home):
    """Fake Colab oauth2 keyring under XDG_CONFIG_HOME/colab-cli/."""
    cfg_home = Path(home) / "colab-cli"
    cfg_home.mkdir(parents=True, exist_ok=True)
    # keyring.enc must be >20 bytes; ctl checks .keyring.key (also write .key).
    (cfg_home / "keyring.enc").write_bytes(b"x" * 32)
    (cfg_home / ".keyring.key").write_text("fake-keyring-key\n", encoding="utf-8")
    (cfg_home / ".key").write_text("fake-keyring-key\n", encoding="utf-8")


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _check_ok(value):
    """Healthz check values are bools; tolerate {ok: bool} dicts too."""
    if isinstance(value, dict):
        return bool(value.get("ok"))
    return bool(value)


class _CtlRound2TestCase(unittest.TestCase):
    """Fresh JARVIS_HOME + freshly loaded ctl module per TestCase class."""

    AUTH_READY = False

    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home()
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        for key in SECRET_ENV_KEYS:
            os.environ.pop(key, None)
        try:
            cls.ctl = _load_ctl(cls.home)
            if cls.AUTH_READY:
                _make_auth_ready(cls.home)
        except Exception:
            shutil.rmtree(cls.home, ignore_errors=True)
            cls._restore_env()
            raise

    @classmethod
    def _restore_env(cls):
        for key, value in cls._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)
        if hasattr(cls, "_saved_env"):
            cls._restore_env()

    def require(self, *names):
        for name in names:
            self.assertTrue(
                hasattr(self.ctl, name),
                "jarvis-ctl is missing %r (Agent A2 contract not landed yet?)" % name,
            )

    def _reaped_child_pid(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "pass"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        pid = proc.pid
        proc.wait(timeout=30)
        return pid

    def _write_json_at(self, path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def _state_path(self, name, const_name=None):
        if const_name:
            value = getattr(self.ctl, const_name, None)
            if value:
                return Path(value)
        return Path(self.ctl.STATE_DIR) / name


class TestPureRound2(_CtlRound2TestCase):
    def test_round2_contract_surface(self):
        # Repo config json gains the job exec timeout key (C2 config edit).
        cfg = json.loads(CONFIG_JSON_PATH.read_text(encoding="utf-8"))
        self.assertEqual(cfg.get("job_exec_timeout_sec"), 1800)
        self.require(
            "classify_failure", "runtime_mismatch", "_pid_alive",
            "snapshot_fresh", "_decode_partial", "_healthz_checks",
            "_watchdog_alive", "run_colab", "watchdog_tick", "dispatch_job",
            "record_lesson", "load_lessons", "DEFAULT_CONFIG",
        )
        self.assertEqual(self.ctl.DEFAULT_CONFIG.get("job_exec_timeout_sec"), 1800)

    def test_classify_failure_fatal(self):
        self.require("classify_failure")
        cases = [
            (1, "Traceback (most recent call last):\nSyntaxError: invalid syntax\n", ""),
            (1, "", "Traceback (most recent call last):\nModuleNotFoundError: No module named 'nope'"),
            (1, "", "Authentication failed: token rejected"),
        ]
        for marker in (
            "IndentationError: unexpected indent",
            "ImportError: cannot import name 'x'",
            "NameError: name 'y' is not defined",
            "TypeError: unsupported operand",
            "AttributeError: 'int' object has no attribute 'z'",
            "AssertionError: assert False",
            "401 Unauthorized",
            "invalid api key provided",
        ):
            cases.append((1, "", marker))
        for rc, out, err in cases:
            with self.subTest(rc=rc, out=out[:40], err=err[:40]):
                self.assertEqual(self.ctl.classify_failure(rc, out, err), "fatal")

    def test_classify_failure_retryable(self):
        self.require("classify_failure")
        cases = [
            (1, "", "connection reset by peer"),
            (1, 'JARVIS_CKPT_JSON:{"step": 1}\n', "Simulated Colab session termination mid-job"),
            (1, "some generic failure", "boom"),
            (1, "", ""),
            (124, "", "colab command timed out after 1s"),
        ]
        for rc, out, err in cases:
            with self.subTest(rc=rc, out=out[:40], err=err[:40]):
                self.assertEqual(self.ctl.classify_failure(rc, out, err), "retryable")

    def test_runtime_mismatch_table(self):
        self.require("runtime_mismatch")
        cases = [
            ("t4", "CPU", True),
            ("gpu", "CPU Standard", True),
            ("cpu", "GPU T4", False),
            ("high-mem", "CPU", False),
            ("t4", "", False),
            ("a100", None, False),
            ("l4", "cpu", True),
            ("t4", "GPU T4", False),
        ]
        for requested, hardware, expected in cases:
            with self.subTest(requested=requested, hardware=hardware):
                self.assertIs(
                    self.ctl.runtime_mismatch(requested, hardware), expected)

    def test_pid_alive_self_and_invalid(self):
        self.require("_pid_alive")
        self.assertIs(self.ctl._pid_alive(os.getpid()), True)
        for bad in (0, None, -1, -9999, "1234", 12.5):
            with self.subTest(pid=repr(bad)):
                self.assertIs(self.ctl._pid_alive(bad), False)

    def test_pid_alive_reaped_child(self):
        self.require("_pid_alive")
        pid = self._reaped_child_pid()
        self.assertGreater(pid, 0)
        self.assertIs(self.ctl._pid_alive(pid), False)

    def test_snapshot_fresh_bounds(self):
        self.require("snapshot_fresh")
        now = 1700000000
        threshold = 100  # fresh window is threshold * 3 = 300s
        cases = [
            ({"last_checked_ts": 0}, False),
            ({}, False),
            ({"last_checked_ts": now}, True),
            ({"last_checked_ts": now - 299}, True),
            ({"last_checked_ts": now - 300}, True),
            ({"last_checked_ts": now - 301}, False),
            ({"last_checked_ts": now - 3600}, False),
        ]
        for snap, expected in cases:
            with self.subTest(snap=snap):
                self.assertIs(
                    self.ctl.snapshot_fresh(snap, now, threshold), expected)

    def test_decode_partial(self):
        self.require("_decode_partial")
        self.assertEqual(self.ctl._decode_partial(None), "")
        self.assertEqual(self.ctl._decode_partial("abc"), "abc")
        self.assertEqual(self.ctl._decode_partial(b"abc"), "abc")
        self.assertIn("\ufffd", self.ctl._decode_partial(b"\xff\xfe"))


class TestHealthzRound2(_CtlRound2TestCase):
    def _healthz(self):
        self.require("_healthz_checks")
        checks = self.ctl._healthz_checks()
        self.assertIsInstance(checks, dict)
        return checks

    def _check(self, checks, name):
        self.assertIn(name, checks, "healthz checks missing %r: %r" % (name, checks))
        return _check_ok(checks[name])

    def _write_heartbeat_and_snapshot(self, watchdog_pid, last_checked_ts):
        now = int(time.time())
        self._write_json_at(
            self._state_path("heartbeat.json", "HEARTBEAT_PATH"),
            {
                "epoch": now,
                "ts": _iso(now),
                "source": "watchdog",
                "watchdog_pid": watchdog_pid,
            },
        )
        self._write_json_at(
            self._state_path("colab_snapshot.json", "SNAPSHOT_PATH"),
            {
                "session_name": "jarvis-colab",
                "last_checked_ts": last_checked_ts,
                "last_status": "unknown",
            },
        )

    def test_healthz_watchdog_alive_and_snapshot_fresh(self):
        now = int(time.time())
        self._write_heartbeat_and_snapshot(os.getpid(), now)
        checks = self._healthz()
        self.assertTrue(self._check(checks, "watchdog_alive"),
                        "watchdog_alive not true: %r" % (checks,))
        self.assertTrue(self._check(checks, "snapshot_fresh"),
                        "snapshot_fresh not true: %r" % (checks,))

    def test_healthz_watchdog_dead_pid(self):
        dead_pid = self._reaped_child_pid()
        now = int(time.time())
        self._write_heartbeat_and_snapshot(dead_pid, now)
        checks = self._healthz()
        self.assertFalse(self._check(checks, "watchdog_alive"),
                         "watchdog_alive should be false for dead pid: %r" % (checks,))
        self.assertTrue(self._check(checks, "snapshot_fresh"),
                        "snapshot_fresh should stay true: %r" % (checks,))

    def test_healthz_snapshot_stale(self):
        self._write_heartbeat_and_snapshot(os.getpid(), 0)
        checks = self._healthz()
        self.assertTrue(self._check(checks, "watchdog_alive"),
                        "watchdog_alive should stay true: %r" % (checks,))
        self.assertFalse(self._check(checks, "snapshot_fresh"),
                         "snapshot_fresh should be false for last_checked=0: %r" % (checks,))


class TestRunColabRound2(_CtlRound2TestCase):
    AUTH_READY = True

    def _install_fake_colab(self, body):
        self.require("run_colab", "COLAB_BIN")
        script = self.home / "fake-colab"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!%s\n%s" % (sys.executable, body), encoding="utf-8")
        script.chmod(0o755)
        self.ctl.COLAB_BIN = str(script)
        return script

    def test_run_colab_success_passthrough(self):
        self._install_fake_colab("print('FAKE_COLAB_OK', flush=True)\n")
        rc, out, err = self.ctl.run_colab(["exec"], timeout=10)
        self.assertEqual(rc, 0, "rc=%r out=%r err=%r" % (rc, out, err))
        self.assertIn("FAKE_COLAB_OK", out)

    def test_run_colab_timeout_returns_partial_stdout(self):
        self._install_fake_colab(
            "import time\n"
            "print('JARVIS_CKPT_JSON:{\"step\": 7}', flush=True)\n"
            "time.sleep(10)\n"
        )
        rc, out, err = self.ctl.run_colab(["exec"], timeout=1)
        self.assertEqual(rc, 124, "rc=%r out=%r err=%r" % (rc, out, err))
        self.assertIn('JARVIS_CKPT_JSON:{"step": 7}', out,
                      "partial stdout lost on timeout: out=%r err=%r" % (out, err))


class TestWatchdogTickRound2(_CtlRound2TestCase):
    AUTH_READY = True

    def _seed_snapshot(self):
        # No jobs in this fresh home; jarvis-colab not expected active.
        self._write_json_at(
            self._state_path("colab_snapshot.json", "SNAPSHOT_PATH"),
            {
                "session_name": "jarvis-colab",
                "runtime_requested": "cpu",
                "expected_active": False,
                "last_checked_ts": 0,
                "last_status": "unknown",
                "last_activity_ts": 0,
            },
        )

    def _read_snapshot(self):
        path = self._state_path("colab_snapshot.json", "SNAPSHOT_PATH")
        self.assertTrue(path.is_file(), "snapshot file not written at %s" % path)
        return json.loads(path.read_text(encoding="utf-8"))

    def _alerts_text(self):
        path = self._state_path("alerts.jsonl", "ALERTS_PATH")
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8")

    def _assert_snapshot_recent(self, snap):
        checked = int(snap.get("last_checked_ts") or 0)
        self.assertGreater(checked, 0, "snapshot last_checked_ts not set: %r" % (snap,))
        self.assertLessEqual(
            abs(int(time.time()) - checked), 120,
            "snapshot last_checked_ts not recent: %r" % (snap,))

    def test_watchdog_sessions_unreachable(self):
        self.require("watchdog_tick", "run_colab", "recover_colab")
        self._seed_snapshot()
        with mock.patch.object(self.ctl, "run_colab",
                               return_value=(1, "", "Forbidden")) as m_run, \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True}) as m_recover:
            result = self.ctl.watchdog_tick()
        self.assertIsInstance(result, dict)
        self.assertTrue(m_run.called, "watchdog_tick did not call run_colab")
        self.assertIs(result.get("sessions_unreachable"), True,
                      "result=%r" % (result,))
        m_recover.assert_not_called()
        snap = self._read_snapshot()
        self.assertEqual(snap.get("last_status"), "sessions_unreachable",
                         "snapshot=%r" % (snap,))
        self.assertEqual(snap.get("sessions_rc"), 1, "snapshot=%r" % (snap,))
        self._assert_snapshot_recent(snap)
        self.assertNotIn("COLAB_SESSION_LOST", self._alerts_text())

    def test_watchdog_sessions_ok_empty_not_found(self):
        self.require("watchdog_tick", "run_colab", "recover_colab")
        self._seed_snapshot()
        with mock.patch.object(self.ctl, "run_colab",
                               return_value=(0, "", "")) as m_run, \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True}) as m_recover:
            result = self.ctl.watchdog_tick()
        self.assertIsInstance(result, dict)
        self.assertTrue(m_run.called, "watchdog_tick did not call run_colab")
        self.assertIs(result.get("sessions_unreachable"), False,
                      "result=%r" % (result,))
        m_recover.assert_not_called()
        snap = self._read_snapshot()
        self.assertEqual(snap.get("last_status"), "not_found",
                         "snapshot=%r" % (snap,))
        self._assert_snapshot_recent(snap)
        self.assertNotIn("COLAB_SESSION_LOST", self._alerts_text())


class TestLessonsRaceRound2(_CtlRound2TestCase):
    def test_record_lesson_thread_race(self):
        self.require("record_lesson", "load_lessons")
        count = 8
        barrier = threading.Barrier(count)
        errors = []

        def worker(i):
            try:
                barrier.wait(timeout=15)
                self.ctl.record_lesson("race", "lesson %d" % i, source="manual")
            except Exception as exc:  # collected and asserted below
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(i,), daemon=True)
            for i in range(count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertFalse(any(t.is_alive() for t in threads),
                         "lesson worker threads did not finish")
        self.assertEqual(errors, [])
        texts = {
            rec.get("text")
            for rec in self.ctl.load_lessons()
            if isinstance(rec, dict) and rec.get("kind") == "race"
        }
        self.assertEqual(texts, {"lesson %d" % i for i in range(count)})


class TestDispatchJobRound2(_CtlRound2TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("dispatch_job", "ensure_colab_session", "run_colab",
                     "recover_colab", "CONFIG_PATH", "STATE_DIR", "JOBS_DIR")
        self._write_json_at(Path(self.ctl.CONFIG_PATH),
                            {"retry_backoff_sec": [0, 0]})
        self.script_path = self.home / "round2_script.py"
        self.script_path.write_text("print('round2 hello')\n", encoding="utf-8")

    def _read_job(self, job_id):
        path = Path(self.ctl.JOBS_DIR) / ("%s.json" % job_id)
        self.assertTrue(path.is_file(), "job file not written at %s" % path)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_dispatch_fatal_single_attempt(self):
        calls = []

        def fake_run_colab(*args, **kwargs):
            calls.append((args, kwargs))
            return (1, "Traceback (most recent call last):\nSyntaxError: invalid syntax\n", "")

        with mock.patch.object(self.ctl, "ensure_colab_session",
                               return_value={"ok": True}) as m_ensure, \
                mock.patch.object(self.ctl, "run_colab",
                                  side_effect=fake_run_colab) as m_run, \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True}) as m_recover:
            result = self.ctl.dispatch_job(str(self.script_path),
                                           job_id="job-fatal-r2")
        self.assertIs(result.get("ok"), False, "result=%r" % (result,))
        self.assertTrue(m_ensure.called)
        self.assertEqual(len(calls), 1,
                         "fatal job must not retry: calls=%r result=%r" % (calls, result))
        self.assertEqual(m_run.call_count, 1)
        m_recover.assert_not_called()
        job = self._read_job("job-fatal-r2")
        self.assertEqual(job.get("failure_class"), "fatal", "job=%r" % (job,))
        self.assertEqual(job.get("status"), "failed", "job=%r" % (job,))

    def test_dispatch_retryable_then_success(self):
        calls = []

        def fake_run_colab(*args, **kwargs):
            calls.append((args, kwargs))
            if len(calls) == 1:
                return (1, "", "connection reset by peer")
            return (0, "DONE_OK", "")

        with mock.patch.object(self.ctl, "ensure_colab_session",
                               return_value={"ok": True}), \
                mock.patch.object(self.ctl, "run_colab",
                                  side_effect=fake_run_colab) as m_run, \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True}):
            result = self.ctl.dispatch_job(str(self.script_path),
                                           job_id="job-retry-r2")
        self.assertIs(result.get("ok"), True, "result=%r" % (result,))
        self.assertEqual(len(calls), 2,
                         "retryable job should complete on attempt 2: %r" % (calls,))
        self.assertEqual(m_run.call_count, 2)
        job = self._read_job("job-retry-r2")
        self.assertEqual(job.get("status"), "completed", "job=%r" % (job,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
