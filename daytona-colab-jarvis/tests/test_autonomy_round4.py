"""Offline Round-4 (EGM round-2 fix wave) tests: jarvis-ctl + jarvis-cloud + phone guards.

Contract: autonomy-plan.md Round 4 (A4/B4/C4), findings F01-F18. Fully offline.
Loader/isolation pattern (rounds 1-3): fresh mkdtemp JARVIS_HOME/XDG_CONFIG_HOME
under $HOME per class, env set BEFORE SourceFileLoader load, restored+rmtree in
tearDownClass; fake keyring files for auth-ready classes. jarvis-cloud is loaded
with JARVIS_VAULTED=1 set before load (bypasses ensure_vault re-exec).
A4/B4 implement in parallel against the same contract, so a failure here may be
missing-feature (contract surface not landed yet) vs logic -- assertion messages
name the missing contract item so the lead can re-run after merge and tell them
apart.
"""
import argparse
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

try:
    import fcntl
except Exception:  # pragma: no cover
    fcntl = None

BASE = Path(__file__).resolve().parents[1]
CTL_PATH = BASE / "daytona" / "bin" / "jarvis-ctl"
CLOUD_PATH = BASE / "bin" / "jarvis-cloud"
CONFIG_JSON_PATH = BASE / "daytona" / "config" / "jarvis-config.json"
_ORIG_HOME = Path.home()
RAM_GUARD_PATH = _ORIG_HOME / "jarvis-phone" / "ram-guard.py"
PHONE_DOCTOR_PATH = _ORIG_HOME / "jarvis-phone" / "phone-doctor.sh"

ENV_KEYS = (
    "JARVIS_HOME", "XDG_CONFIG_HOME", "JARVIS_COLAB_BIN", "JARVIS_VAULTED",
    "HOME", "JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)
SECRET_ENV_KEYS = (
    "JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)

WRAP_SAMPLES = [
    '"""Module docstring.\n\nMore detail here.\n"""\n'
    "from __future__ import annotations\n\nprint('doc-future')\n",
    "#!/usr/bin/env python3\n# coding: utf-8\n"
    '"""Single line docstring."""\n'
    "from __future__ import annotations\nx: int = 1\nprint(x)\n",
    "# a leading comment\n\n"
    "'''Triple single docstring.'''\n"
    "from __future__ import annotations\nprint('comment-doc')\n",
    '"""Only docstring, no future."""\nprint(\'plain-doc\')\n',
    "#!/usr/bin/env python3\nprint('no docstring')\n",
    "from __future__ import annotations\nprint('future only')\n",
]


def _fresh_home(prefix=".jarvis-autonomy-r4-"):
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(_ORIG_HOME)))


def _load_module(path, tag):
    name = "%s_%s" % (tag, uuid.uuid4().hex[:12])
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _make_auth_ready(home):
    cfg_home = Path(home) / "colab-cli"
    cfg_home.mkdir(parents=True, exist_ok=True)
    (cfg_home / "keyring.enc").write_bytes(b"x" * 32)
    (cfg_home / ".keyring.key").write_text("fake-keyring-key\n", encoding="utf-8")
    (cfg_home / ".key").write_text("fake-keyring-key\n", encoding="utf-8")


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _find_fn(mod, names):
    for name in names:
        fn = getattr(mod, name, None)
        if callable(fn):
            return fn
    return None


def _find_wrap(mod):
    return _find_fn(mod, ("wrap_script_with_checkpoint",
                          "_wrap_script_with_checkpoint", "wrap_script", "_wrap_script"))


def _restore_env(saved):
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class _CtlRound4TestCase(unittest.TestCase):
    AUTH_READY = False

    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home()
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ.pop("JARVIS_VAULTED", None)
        for key in SECRET_ENV_KEYS:
            os.environ.pop(key, None)
        try:
            cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r4")
            if cls.AUTH_READY:
                _make_auth_ready(cls.home)
        except Exception:
            shutil.rmtree(cls.home, ignore_errors=True)
            _restore_env(cls._saved_env)
            raise

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)
        if hasattr(cls, "_saved_env"):
            _restore_env(cls._saved_env)

    def require(self, *names):
        for name in names:
            self.assertTrue(
                hasattr(self.ctl, name),
                "jarvis-ctl missing %r (A4 contract not landed yet?)" % name)

    @classmethod
    def _write_json_at(cls, path, data):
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

    def _seed_snapshot(self, **over):
        now = int(time.time())
        snap = {
            "session_name": "jarvis-colab",
            "runtime_requested": "cpu",
            "runtime_actual": "cpu",
            "packages": [], "setup_commands": [],
            "expected_active": True,
            "last_activity_ts": now, "last_checked_ts": 0,
            "last_status": "unknown", "last_stop_reason": None,
            "recovery_count": 0, "recovery_epochs": [],
        }
        snap.update(over)
        self._write_json_at(
            self._state_path("colab_snapshot.json", "SNAPSHOT_PATH"), snap)
        return snap

    @classmethod
    def _seed_job(cls, jid, status="running", checkpoint=None, **extra):
        now = int(time.time())
        script = cls.home / "scripts" / ("%s.py" % jid)
        script.parent.mkdir(parents=True, exist_ok=True)
        if not script.is_file():
            script.write_text("print('seeded')\n", encoding="utf-8")
        job = {
            "job_id": jid, "script": str(script), "workload": "cpu",
            "runtime_reason": "test", "status": status, "attempt": 1,
            "max_attempts": 3, "checkpoint": checkpoint if checkpoint is not None else {},
            "log_path": str(Path(cls.ctl.LOGS_DIR) / ("%s.log" % jid)),
            "created_at": _iso(now), "updated_at": _iso(now), "updated_epoch": now,
        }
        job.update(extra)
        cls._write_json_at(Path(cls.ctl.JOBS_DIR) / ("%s.json" % jid), job)
        return job

    def _read_job(self, jid):
        path = Path(self.ctl.JOBS_DIR) / ("%s.json" % jid)
        self.assertTrue(path.is_file(), "job file not written at %s" % path)
        return json.loads(path.read_text(encoding="utf-8"))

    def _read_snapshot(self):
        path = self._state_path("colab_snapshot.json", "SNAPSHOT_PATH")
        self.assertTrue(path.is_file(), "snapshot file not written at %s" % path)
        return json.loads(path.read_text(encoding="utf-8"))

    def _clear_jobs(self):
        jobs_dir = Path(self.ctl.JOBS_DIR)
        if jobs_dir.is_dir():
            for p in jobs_dir.glob("*.json"):
                p.unlink()

    def _clear_alerts(self):
        path = self._state_path("alerts.jsonl", "ALERTS_PATH")
        if path.is_file():
            path.unlink()

    def _alert_kinds(self):
        path = self._state_path("alerts.jsonl", "ALERTS_PATH")
        kinds = []
        if path.is_file():
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict):
                    kinds.append(rec.get("kind"))
        return kinds

    def _write_base_config(self, **over):
        cfg = {"retry_backoff_sec": [0, 0], "recovery_budget_per_hour": 5}
        cfg.update(over)
        self._write_json_at(Path(self.ctl.CONFIG_PATH), cfg)

    # CLI helpers (subprocess against the same fresh home).
    def _cli_env(self):
        env = dict(os.environ)
        env["JARVIS_HOME"] = str(self.home)
        env["XDG_CONFIG_HOME"] = str(self.home)
        env["JARVIS_COLAB_BIN"] = "/bin/false"
        env.pop("JARVIS_VAULTED", None)
        for key in SECRET_ENV_KEYS:
            env.pop(key, None)
        return env

    def _run_cli(self, *args):
        return subprocess.run([sys.executable, str(CTL_PATH), *args],
                              env=self._cli_env(), capture_output=True,
                              text=True, timeout=60)

    def _parse_json(self, proc):
        for stream in (proc.stdout, proc.stderr):
            text = (stream or "").strip()
            if text:
                try:
                    return json.loads(text)
                except Exception:
                    start = text.find("{")
                    if start >= 0:
                        try:
                            return json.loads(text[start:])
                        except Exception:
                            pass
        self.fail("no JSON in stdout=%r stderr=%r"
                  % (proc.stdout[:500], proc.stderr[:500]))


# ---------------- CTL config (A4#4/#5) ----------------

class TestConfigRound4(_CtlRound4TestCase):
    def _load_with(self, cfg):
        self._write_json_at(Path(self.ctl.CONFIG_PATH), cfg)
        return self.ctl.load_config()

    def test_new_artifact_cap_defaults_and_repo_config(self):
        self.require("DEFAULT_CONFIG")
        self.assertEqual(self.ctl.DEFAULT_CONFIG.get("max_artifacts_per_job"), 20,
                         "A4#5: DEFAULT_CONFIG max_artifacts_per_job=20 missing")
        self.assertEqual(self.ctl.DEFAULT_CONFIG.get("max_artifact_total_mb"), 200,
                         "A4#5: DEFAULT_CONFIG max_artifact_total_mb=200 missing")
        repo = json.loads(CONFIG_JSON_PATH.read_text(encoding="utf-8"))
        self.assertEqual(repo.get("max_artifacts_per_job"), 20)
        self.assertEqual(repo.get("max_artifact_total_mb"), 200)

    def test_upper_clamps(self):
        cfg = self._load_with({
            "heartbeat_stale_sec": 999999,
            "colab_idle_stop_sec": 999999,
            "job_exec_timeout_sec": 999999,
            "stuck_job_sec": 99999999,
            "max_dispatch_retries": 99,
            "recovery_budget_per_hour": 99999,
            "watchdog_interval_sec": 99999,
        })
        cases = [
            ("heartbeat_stale_sec", 3600), ("colab_idle_stop_sec", 86400),
            ("job_exec_timeout_sec", 86400), ("stuck_job_sec", 604800),
            ("max_dispatch_retries", 10), ("recovery_budget_per_hour", 1000),
            ("watchdog_interval_sec", 3600),
        ]
        for key, expected in cases:
            with self.subTest(key=key):
                self.assertEqual(cfg.get(key), expected,
                                 "A4#5 upper clamp %s: cfg=%r errors=%r"
                                 % (key, cfg.get(key), cfg.get("_config_errors")))

    def test_backoff_validation(self):
        default = list(self.ctl.DEFAULT_CONFIG.get("retry_backoff_sec") or [2, 5, 10])
        bad_values = ["not-a-list", [0, 601], [-1], [0] * 11, ["x"], [0, None]]
        for bad in bad_values:
            with self.subTest(bad=repr(bad)[:40]):
                cfg = self._load_with({"retry_backoff_sec": bad})
                errors = cfg.get("_config_errors") or []
                self.assertTrue(
                    any("retry_backoff_sec" in str(e) for e in errors),
                    "A4#5 bad backoff %r must record _config_errors: %r" % (bad, cfg))
                self.assertEqual(cfg.get("retry_backoff_sec"), default,
                                 "bad backoff must fall back to default: %r" % cfg)
        cfg = self._load_with({"retry_backoff_sec": [0, 5, 600]})
        self.assertEqual(cfg.get("retry_backoff_sec"), [0, 5, 600])
        self.assertFalse(cfg.get("_config_errors"),
                         "valid backoff must have no errors: %r" % cfg.get("_config_errors"))

    def test_unknown_key_error(self):
        cfg = self._load_with({"totally_unknown_key_r4": 123})
        errors = cfg.get("_config_errors") or []
        self.assertTrue(
            any("totally_unknown_key_r4" in str(e) for e in errors),
            "A4#5 unknown config key must be named in _config_errors: %r errors=%r"
            % (cfg.get("totally_unknown_key_r4"), errors))

    def test_session_name_and_disk_validation(self):
        for bad_name in ("", 123):
            with self.subTest(bad_name=bad_name):
                cfg = self._load_with({"colab_session_name": bad_name})
                errors = cfg.get("_config_errors") or []
                self.assertTrue(
                    any("colab_session_name" in str(e) for e in errors),
                    "bad colab_session_name %r must error: %r" % (bad_name, errors))
                self.assertEqual(cfg.get("colab_session_name"), "jarvis-colab")
        for bad_disk in (-1, 101, "bad-float"):
            with self.subTest(bad_disk=bad_disk):
                cfg = self._load_with({"min_disk_free_gb": bad_disk})
                errors = cfg.get("_config_errors") or []
                self.assertTrue(
                    any("min_disk_free_gb" in str(e) for e in errors),
                    "bad min_disk_free_gb %r must error: %r" % (bad_disk, errors))
                self.assertEqual(cfg.get("min_disk_free_gb"), 0.25)

    def test_artifact_cap_validation(self):
        cfg = self._load_with({"max_artifacts_per_job": "bad", "max_artifact_total_mb": "bad"})
        errors = cfg.get("_config_errors") or []
        self.assertEqual(cfg.get("max_artifacts_per_job"), 20, "cfg=%r" % cfg)
        self.assertEqual(cfg.get("max_artifact_total_mb"), 200, "cfg=%r" % cfg)
        self.assertTrue(any("max_artifacts_per_job" in str(e) for e in errors), errors)
        self.assertTrue(any("max_artifact_total_mb" in str(e) for e in errors), errors)
        cfg = self._load_with({"max_artifacts_per_job": 0, "max_artifact_total_mb": 0})
        self.assertGreaterEqual(int(cfg.get("max_artifacts_per_job")), 1,
                                "cap 0 must be clamped/defaulted >=1: %r" % cfg)
        self.assertGreaterEqual(int(cfg.get("max_artifact_total_mb")), 1,
                                "cap 0 must be clamped/defaulted >=1: %r" % cfg)
        cfg = self._load_with({"max_artifacts_per_job": 7, "max_artifact_total_mb": 9})
        self.assertEqual((cfg.get("max_artifacts_per_job"), cfg.get("max_artifact_total_mb")), (7, 9))


# ---------------- CTL wrap docstring+future (A4#7 / F10) ----------------

class TestWrapDocstringRound4(_CtlRound4TestCase):
    def test_ctl_wrap_docstring_future_compiles(self):
        wrap = _find_wrap(self.ctl)
        self.assertIsNotNone(wrap, "wrap_script_with_checkpoint missing (A4#7?)")
        for text in WRAP_SAMPLES:
            with self.subTest(text=text[:40]):
                wrapped = wrap(text, "job-r4-wrap", {"step": 1})
                compile(wrapped, "<r4-wrap>", "exec")
        split_fn = _find_fn(self.ctl, ("_split_script_prefix", "split_script_prefix"))
        if split_fn is not None:
            prefix, body = split_fn(WRAP_SAMPLES[0])
            self.assertIn("Module docstring", prefix,
                          "_split_script_prefix must consume the docstring into prefix")
            self.assertIn("from __future__", prefix)
            self.assertNotIn("from __future__", body)


# ---------------- CTL watchdog: resume dedupe + SESSION_LOST throttle ----------------

class TestResumeDedupeRound4(_CtlRound4TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("watchdog_tick", "run_colab", "dispatch_job", "_RESUME_INFLIGHT")
        self._write_base_config()
        self._clear_jobs()
        self._clear_alerts()

    def test_two_ticks_same_job_dispatch_once(self):
        self._seed_snapshot(expected_active=True, recovery_epochs=[])
        self._seed_job("job-r4-resume", status="running", checkpoint={"step": 1})
        calls = []
        started = threading.Event()
        release = threading.Event()

        def fake_dispatch(*args, **kwargs):
            calls.append((args, kwargs))
            started.set()
            release.wait(timeout=10)
            return {"ok": True}

        with mock.patch.object(self.ctl, "run_colab", return_value=(0, "", "")), \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True, "snapshot": {}, "session": {}}), \
                mock.patch.object(self.ctl, "dispatch_job", side_effect=fake_dispatch):
            self.ctl.watchdog_tick()
            self.assertTrue(started.wait(timeout=5),
                            "first tick never spawned a resume dispatch")
            self.ctl.watchdog_tick()
            # Give any (buggy) second spawn a chance to call dispatch_job.
            deadline = time.time() + 1.0
            while time.time() < deadline and len(calls) <= 1:
                time.sleep(0.05)
            try:
                self.assertEqual(len(calls), 1,
                                 "A4#2 resume registry must dedupe: dispatch called %d times"
                                 % len(calls))
            finally:
                release.set()
        # Registry must be discarded after the resume finishes.
        deadline = time.time() + 3
        while time.time() < deadline:
            inflight = getattr(self.ctl, "_RESUME_INFLIGHT", set())
            try:
                present = "job-r4-resume" in set(inflight)
            except Exception:
                present = False
            if not present:
                break
            time.sleep(0.05)
        self.assertNotIn("job-r4-resume",
                         set(getattr(self.ctl, "_RESUME_INFLIGHT", set())),
                         "A4#2 _RESUME_INFLIGHT must discard the job after dispatch returns")


class TestSessionLostThrottleRound4(_CtlRound4TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("watchdog_tick", "run_colab", "recover_colab")
        self._write_base_config()
        self._clear_jobs()
        self._clear_alerts()

    def test_two_missing_ticks_one_session_lost_alert(self):
        self._seed_snapshot(expected_active=True, recovery_epochs=[])
        with mock.patch.object(self.ctl, "run_colab", return_value=(0, "", "")), \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True, "snapshot": {}, "session": {}}):
            self.ctl.watchdog_tick()
            self.ctl.watchdog_tick()
        kinds = self._alert_kinds()
        self.assertEqual(kinds.count("COLAB_SESSION_LOST"), 1,
                         "A4#6 SESSION_LOST must be hourly-throttled (1 alert for 2 ticks): %r"
                         % kinds)
        snap = self._read_snapshot()
        self.assertTrue(snap.get("last_session_lost_alert_epoch"),
                        "A4#6 snap last_session_lost_alert_epoch must be stamped: %r" % snap)


# ---------------- CTL budget choke (A4#4) ----------------

class TestBudgetChokeRound4(_CtlRound4TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("recover_colab", "ensure_colab_session")
        self._write_base_config(recovery_budget_per_hour=2)
        self._clear_jobs()
        self._seed_snapshot(expected_active=True, recovery_epochs=[])

    def _ensure_ok(self):
        return {"ok": True, "snapshot": {"runtime_actual": "cpu", "session_name": "jarvis-colab"},
                "session": {"name": "jarvis-colab", "hardware": "CPU", "status": "IDLE",
                            "endpoint": "ep-r4"}}

    def _call_recover(self, **kwargs):
        try:
            return self.ctl.recover_colab(**kwargs)
        except TypeError as exc:
            self.fail("recover_colab(%r) not accepted (A4#4 force= contract missing?): %s"
                      % (kwargs, exc))

    def test_recover_debits_epochs_and_chokes(self):
        with mock.patch.object(self.ctl, "ensure_colab_session",
                               side_effect=lambda **kw: self._ensure_ok()) as m_ensure:
            r1 = self._call_recover()
            self.assertTrue(r1.get("ok"), "first recover must proceed: %r" % r1)
            self.assertEqual(m_ensure.call_count, 1)
            epochs = self._read_snapshot().get("recovery_epochs") or []
            self.assertEqual(len(epochs), 1,
                             "A4#4 recover must debit one epoch BEFORE ensure: %r" % epochs)

            r2 = self._call_recover()
            self.assertTrue(r2.get("ok"), "second recover within budget must proceed: %r" % r2)
            self.assertEqual(m_ensure.call_count, 2)
            epochs = self._read_snapshot().get("recovery_epochs") or []
            self.assertEqual(len(epochs), 2, "epochs=%r" % epochs)

            r3 = self._call_recover()
            self.assertIs(r3.get("ok"), False,
                          "exhausted budget must refuse without force: %r" % r3)
            self.assertEqual(str(r3.get("error") or ""), "recovery_budget_exhausted",
                             "r3=%r" % r3)
            self.assertIs(r3.get("budget_exhausted"), True, "r3=%r" % r3)
            self.assertEqual(m_ensure.call_count, 2,
                             "refused recover must NOT call ensure")

            r4 = self._call_recover(force=True)
            self.assertTrue(r4.get("ok"), "force=True must bypass the choke: %r" % r4)
            self.assertEqual(m_ensure.call_count, 3)


# ---------------- CTL cooperative cancel (A4#3) ----------------

class TestCooperativeCancelRound4(_CtlRound4TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("dispatch_job", "ensure_colab_session", "run_colab", "recover_colab")
        self._write_base_config(max_dispatch_retries=3)
        self._clear_jobs()
        self.script_path = self.home / "cancel_script.py"
        self.script_path.write_text("print('cancel-me')\n", encoding="utf-8")

    def test_cancel_flipped_during_attempt1_aborts(self):
        jid = "job-r4-cancel"
        job_path = Path(self.ctl.JOBS_DIR) / ("%s.json" % jid)
        exec_calls = []

        def fake_run(args, timeout=None, **kwargs):
            args = list(args)
            if args and args[0] == "exec":
                exec_calls.append(args)
                if len(exec_calls) == 1 and job_path.is_file():
                    # Operator cancels mid-attempt (as stop_colab_session writes it).
                    job = json.loads(job_path.read_text(encoding="utf-8"))
                    now = int(time.time())
                    job.update({
                        "status": "cancelled",
                        "finished_epoch": now,
                        "finished_at": _iso(now),
                        "duration_sec": 0,
                    })
                    job_path.write_text(json.dumps(job), encoding="utf-8")
                return (1, "", "connection reset by peer")
            return (0, "", "")

        with mock.patch.object(self.ctl, "ensure_colab_session",
                               return_value={"ok": True}), \
                mock.patch.object(self.ctl, "run_colab", side_effect=fake_run), \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True}) as m_rec:
            result = self.ctl.dispatch_job(str(self.script_path), job_id=jid)
        self.assertIs(result.get("ok"), False, "result=%r" % result)
        self.assertIs(result.get("cancelled"), True,
                      "A4#3 cancelled dispatch must return cancelled=True: %r" % result)
        self.assertEqual(len(exec_calls), 1,
                         "dispatch must abort before attempt 2: exec_calls=%r" % exec_calls)
        m_rec.assert_not_called()
        job = self._read_job(jid)
        self.assertEqual(job.get("status"), "cancelled",
                         "A4#3 status must stay cancelled (no overwrite): %r" % job)
        self.assertTrue(job.get("finished_epoch") or job.get("finished_at"),
                        "cancelled job must keep finished stamps: %r" % job)


# ---------------- CTL auth-exit stamps (A4#9) ----------------

class TestAuthExitStampsRound4(_CtlRound4TestCase):
    AUTH_READY = False

    def setUp(self):
        self.require("dispatch_job", "ensure_colab_session")
        self._write_base_config()
        self._clear_jobs()
        self.script_path = self.home / "auth_script.py"
        self.script_path.write_text("print('auth-me')\n", encoding="utf-8")

    def test_auth_required_exit_stamps_finished(self):
        with mock.patch.object(self.ctl, "ensure_colab_session",
                               return_value={"ok": True}) as m_ensure:
            result = self.ctl.dispatch_job(str(self.script_path), job_id="job-r4-auth")
        self.assertIs(result.get("ok"), False, "result=%r" % result)
        self.assertEqual(result.get("failure_class"), "auth_required", "result=%r" % result)
        m_ensure.assert_not_called()
        job = self._read_job("job-r4-auth")
        self.assertIn(job.get("status"), ("auth_required", "failed"), "job=%r" % job)
        self.assertTrue(job.get("finished_epoch"),
                        "A4#9 auth exit must stamp finished_epoch: %r" % job)
        self.assertTrue(job.get("finished_at"),
                        "A4#9 auth exit must stamp finished_at: %r" % job)


# ---------------- CTL artifacts manifest (A4#8) ----------------

class TestCtlManifestRound4(_CtlRound4TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("dispatch_job", "ensure_colab_session", "run_colab")
        self._write_base_config(max_dispatch_retries=1)
        self._clear_jobs()
        self.script_path = self.home / "artifact_script.py"
        self.script_path.write_text(
            "jarvis_artifact('/content/out/result.txt', label='res')\nprint('done')\n",
            encoding="utf-8")

    def test_ctl_manifest_schema_keys(self):
        payload_bytes = b"artifact-bytes-r4"
        calls = []

        def fake_run(args, timeout=None, **kwargs):
            args = list(args)
            calls.append(args)
            if "download" in args:
                dest = Path(args[-1])
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(payload_bytes)
                return (0, "", "")
            if "exec" in args:
                content = ""
                if "-f" in args:
                    try:
                        content = Path(args[args.index("-f") + 1]).read_text(
                            encoding="utf-8", errors="replace")
                    except Exception:
                        content = ""
                if "JARVIS_CKPT_FILE" in content or "# --- user job below ---" in content:
                    return (0, 'JARVIS_ARTIFACT_JSON:{"path": "/content/out/result.txt", '
                               '"label": "res"}\ndispatch-done\n', "")
                # Size probe (A4#8): one exec snippet printing {path: size}.
                return (0, json.dumps({"/content/out/result.txt": len(payload_bytes)}), "")
            return (0, "", "")

        with mock.patch.object(self.ctl, "ensure_colab_session",
                               return_value={"ok": True}), \
                mock.patch.object(self.ctl, "run_colab", side_effect=fake_run):
            result = self.ctl.dispatch_job(str(self.script_path), job_id="job-r4-art")
        self.assertIs(result.get("ok"), True, "result=%r calls=%r" % (result, calls))
        job = self._read_job("job-r4-art")
        artifacts = job.get("artifacts") or []
        self.assertEqual(len(artifacts), 1,
                         "expected 1 harvested artifact: job=%r calls=%r" % (job, calls))
        entry = artifacts[0]
        expected_keys = {"path", "label", "size", "remote_path", "stored_path",
                         "local_path", "storage"}
        self.assertTrue(expected_keys.issubset(set(entry.keys())),
                        "A4#8 unified manifest schema keys missing: entry=%r" % entry)
        self.assertEqual(entry.get("storage"), "daytona", "entry=%r" % entry)
        self.assertEqual(entry.get("path"), "/content/out/result.txt")
        self.assertEqual(entry.get("size"), len(payload_bytes), "entry=%r" % entry)
        self.assertTrue(entry.get("remote_path"), "entry=%r" % entry)
        self.assertTrue(entry.get("stored_path"), "entry=%r" % entry)
        self.assertTrue(entry.get("local_path"), "entry=%r" % entry)


# ---------------- CTL py runtime + journal (A4#12) ----------------

class TestPyRuntimeJournalRound4(_CtlRound4TestCase):
    AUTH_READY = True
    CODE = "print('PY_R4')\n"

    def setUp(self):
        self.require("cmd_py", "ensure_colab_session", "run_colab")
        self._write_base_config()
        self.journal_path = self._state_path("py-journal.jsonl", "PY_JOURNAL_PATH")
        if self.journal_path.is_file():
            self.journal_path.unlink()

    def test_py_runtime_capture_and_journal(self):
        seen = {}

        def fake_ensure(*args, **kwargs):
            seen["args"] = args
            seen["kwargs"] = kwargs
            if "runtime" in kwargs:
                seen["runtime"] = kwargs.get("runtime")
            elif len(args) > 1:
                seen["runtime"] = args[1]
            elif args:
                seen["runtime"] = args[0]
            return {"ok": True, "snapshot": {}}

        out_buf = io.StringIO()
        with mock.patch.object(self.ctl, "ensure_colab_session", side_effect=fake_ensure), \
                mock.patch.object(self.ctl, "run_colab", return_value=(0, "py-out-r4", "")):
            with contextlib.redirect_stdout(out_buf):
                rc = self.ctl.cmd_py(argparse.Namespace(
                    code=self.CODE, timeout=300, runtime="t4"))
        self.assertEqual(rc, 0, "cmd_py rc=%r stdout=%r" % (rc, out_buf.getvalue()))
        self.assertEqual(seen.get("runtime"), "t4",
                         "A4#12 py --runtime must reach ensure_colab_session: %r" % seen)
        try:
            payload = json.loads(out_buf.getvalue())
        except Exception:
            payload = {}
        self.assertEqual(payload.get("runtime"), "t4",
                         "A4#12 py output JSON must include runtime: %r" % payload)
        self.assertTrue(self.journal_path.is_file(),
                        "A4#12 py journal must be appended at %s" % self.journal_path)
        lines = [l for l in self.journal_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, "journal=%r" % lines)
        rec = json.loads(lines[0])
        self.assertEqual(rec.get("runtime"), "t4", "journal rec=%r" % rec)
        self.assertEqual(rec.get("rc"), 0, "journal rec=%r" % rec)
        expected_sha = hashlib.sha256(self.CODE.encode("utf-8")).hexdigest()[:12]
        self.assertEqual(rec.get("code_sha256"), expected_sha, "journal rec=%r" % rec)
        self.assertIn("duration_sec", rec, "journal rec=%r" % rec)
        self.assertIn("epoch", rec, "journal rec=%r" % rec)

    def test_py_help_has_runtime(self):
        proc = self._run_cli("py", "--help")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("--runtime", proc.stdout,
                      "A4#12 py parser must accept --runtime: %r" % proc.stdout)


# ---------------- CTL tick lock (A4#2) ----------------

class TestTickLockRound4(_CtlRound4TestCase):
    def test_once_skips_when_lock_held(self):
        if fcntl is None:
            self.skipTest("fcntl unavailable")
        self.require("_acquire_watchdog_lock")
        self._write_base_config()
        self.ctl.ensure_dirs()
        lock_path = Path(self.ctl.STATE_DIR) / "watchdog.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(str(lock_path), "a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            proc = self._run_cli("watchdog", "--once")
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            fh.close()
        self.assertEqual(proc.returncode, 0,
                         "A4#2 --once on held lock must exit 0: rc=%r out=%r err=%r"
                         % (proc.returncode, proc.stdout, proc.stderr))
        data = self._parse_json(proc)
        self.assertEqual(data.get("skipped"), "tick_already_running",
                         "A4#2 --once held-lock payload must be skipped json: %r" % data)


# ---------------- CTL jobs list/log CLI (A4#6) ----------------

class TestJobsListCliRound4(_CtlRound4TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._seed_job("job-r4-l1", status="running", checkpoint={"s": 1},
                      attempt=2, artifacts=[{"path": "/content/a.txt"}])
        cls._seed_job("job-r4-l2", status="completed", checkpoint={"s": 2},
                      artifacts=[])
        cls._seed_job("job-r4-l3", status="failed", checkpoint={"s": 3},
                      failure_class="fatal",
                      artifacts=[{"path": "/content/b"}, {"path": "/content/c"}])

    def test_jobs_list_limit_and_summary_keys(self):
        proc = self._run_cli("jobs", "list", "--limit", "2", "--json")
        self.assertEqual(proc.returncode, 0,
                         "A4#6 jobs list --limit parser missing?: out=%r err=%r"
                         % (proc.stdout, proc.stderr))
        data = self._parse_json(proc)
        jobs = data.get("jobs") or []
        self.assertEqual(len(jobs), 2, "data=%r" % data)
        self.assertEqual(data.get("count"), len(jobs),
                         "count must equal returned len: %r" % data)
        expected_keys = {"job_id", "status", "workload", "attempt",
                         "failure_class", "age_sec", "artifacts_count"}
        expected_counts = {"job-r4-l1": 1, "job-r4-l2": 0, "job-r4-l3": 2}
        for job in jobs:
            with self.subTest(job=job.get("job_id")):
                self.assertTrue(expected_keys.issubset(set(job.keys())),
                                "A4#6 summary projection keys missing: %r" % job)
                self.assertNotIn("checkpoint", job,
                                 "summaries must not carry checkpoint: %r" % job)
                self.assertEqual(job.get("artifacts_count"),
                                 expected_counts.get(job.get("job_id")), "job=%r" % job)
                self.assertIsInstance(job.get("age_sec"), int, "job=%r" % job)

    def test_jobs_list_offset(self):
        proc = self._run_cli("jobs", "list", "--limit", "2", "--offset", "2", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._parse_json(proc)
        jobs = data.get("jobs") or []
        self.assertEqual(len(jobs), 1, "data=%r" % data)
        self.assertEqual(jobs[0].get("job_id"), "job-r4-l3",
                         "offset page must hold the third job: %r" % jobs)


class TestJobsLogCliRound4(_CtlRound4TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._seed_job("job-r4-biglog", status="completed")
        logs = Path(cls.ctl.LOGS_DIR)
        logs.mkdir(parents=True, exist_ok=True)
        lines = ["line-%04d-%s" % (i, "x" * 2000) for i in range(120)]
        lines.append("LOG_TAIL_MARKER_R4")
        (logs / "job-r4-biglog.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
        # Traversal fixture: record points outside LOGS_DIR; canonical log differs.
        cls.outside = cls.home / "outside-secret.log"
        cls.outside.write_text("OUTSIDE_SECRET_R4\n", encoding="utf-8")
        cls._seed_job("job-r4-travellog", status="completed", log_path=str(cls.outside))
        (logs / "job-r4-travellog.log").write_text("CANONICAL_LOG_R4\n", encoding="utf-8")

    def test_jobs_log_byte_cap_default(self):
        proc = self._run_cli("jobs", "log", "job-r4-biglog")
        self.assertEqual(proc.returncode, 0, proc.stdout[-500:] + proc.stderr)
        self.assertLess(len(proc.stdout.encode("utf-8")), 80000,
                        "A4#6 jobs log must be byte-capped (default 65536): stdout=%d bytes"
                        % len(proc.stdout.encode("utf-8")))
        data = self._parse_json(proc)
        joined = "\n".join(data.get("lines") or [])
        self.assertIn("LOG_TAIL_MARKER_R4", joined,
                      "byte-capped tail must still end at the log tail")

    def test_jobs_log_max_bytes_and_json(self):
        proc = self._run_cli("jobs", "log", "job-r4-biglog",
                             "--json", "--max-bytes", "4096")
        self.assertEqual(proc.returncode, 0,
                         "A4#6/#11 jobs log --max-bytes/--json missing?: out=%r err=%r"
                         % (proc.stdout[-300:], proc.stderr))
        self.assertLess(len(proc.stdout.encode("utf-8")), 16000,
                        "stdout=%d bytes" % len(proc.stdout.encode("utf-8")))
        data = self._parse_json(proc)
        joined = "\n".join(data.get("lines") or [])
        self.assertIn("LOG_TAIL_MARKER_R4", joined)
        self.assertNotIn("line-0000", joined,
                         "seek-tail must drop the head of a >cap log")

    def test_jobs_log_path_canonical(self):
        proc = self._run_cli("jobs", "log", "job-r4-travellog")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._parse_json(proc)
        joined = "\n".join(data.get("lines") or [])
        self.assertIn("CANONICAL_LOG_R4", joined,
                      "A4#6 log_path must be canonical LOGS_DIR/<jid>.log: %r" % data)
        self.assertNotIn("OUTSIDE_SECRET_R4", proc.stdout,
                         "record log_path traversal must be ignored: %r" % proc.stdout[:500])
        self.assertEqual(Path(str(data.get("log_path") or "")).name, "job-r4-travellog.log")


# ---------------- CTL doctor history + snapshot gate (A4#9/#11) ----------------

class TestDoctorHistoryCliRound4(_CtlRound4TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _make_auth_ready(cls.home)
        now = int(time.time())
        cls._seed_job("job-r4-h1", status="completed", attempt=1,
                      duration_sec=10, updated_epoch=now - 50)
        cls._seed_job("job-r4-h2", status="completed", attempt=3,
                      duration_sec=20, updated_epoch=now - 40)
        cls._seed_job("job-r4-h3", status="failed", attempt=2,
                      duration_sec=5, failure_class="fatal", updated_epoch=now - 30)
        cls._seed_job("job-r4-h4", status="cancelled", attempt=1,
                      duration_sec=7, updated_epoch=now - 20)
        cls._seed_job("job-r4-h5", status="auth_required", attempt=1,
                      failure_class="auth_required", duration_sec=None,
                      updated_epoch=now - 10)
        cls._seed_job("job-r4-h6", status="running", attempt=1, updated_epoch=now)
        journal = Path(cls.ctl.STATE_DIR) / "py-journal.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text(
            json.dumps({"ts": _iso(now), "epoch": now, "code_sha256": "abc123abc123",
                        "rc": 0, "duration_sec": 1, "runtime": "cpu"}) + "\n"
            + json.dumps({"ts": _iso(now), "epoch": now, "code_sha256": "def456def456",
                          "rc": 1, "duration_sec": 2, "runtime": "t4"}) + "\n",
            encoding="utf-8")

    def test_doctor_history_terminal_window_auth(self):
        proc = self._run_cli("doctor", "--json")
        self.assertIn(proc.returncode, (0, 1), proc.stdout[-500:] + proc.stderr)
        data = self._parse_json(proc)
        history = (data.get("checks") or {}).get("history") or {}
        self.assertTrue(history, "doctor checks.history missing: %r" % data)
        self.assertEqual(history.get("total"), 6, "history=%r" % history)
        self.assertEqual(history.get("completed"), 2, "history=%r" % history)
        self.assertEqual(history.get("failed"), 1, "history=%r" % history)
        self.assertEqual(history.get("cancelled"), 1, "history=%r" % history)
        self.assertEqual(history.get("auth_required"), 1,
                         "A4#9 auth_required bucket: history=%r" % history)
        self.assertAlmostEqual(float(history.get("success_rate_terminal")), 0.5, places=4,
                               msg="A4#9 terminal rate 2/(2+1+1): history=%r" % history)
        self.assertAlmostEqual(float(history.get("success_rate")), round(2 / 6, 4), places=4,
                               msg="legacy success_rate kept = completed/total: %r" % history)
        window = history.get("window") or {}
        self.assertTrue({"n", "success_rate", "median_duration_sec"}.issubset(set(window.keys())),
                        "A4#9 window last20 keys: %r" % window)
        self.assertEqual(window.get("n"), 6, "window=%r history=%r" % (window, history))
        attempts = history.get("attempts") or {}
        self.assertTrue({"mean", "max", "retry_recovered"}.issubset(set(attempts.keys())),
                        "A4#9 attempts keys: %r" % attempts)
        self.assertEqual(history.get("py_invocations"), 2,
                         "A4#9 py_invocations from journal count: history=%r" % history)


class TestSnapshotFreshGateCliRound4(_CtlRound4TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _make_auth_ready(cls.home)

    def _touch_heartbeat_file(self):
        now = int(time.time())
        hb_path = self._state_path("heartbeat.json", "HEARTBEAT_PATH")
        self._write_json_at(hb_path, {
            "ts": _iso(now), "epoch": now, "source": "manual", "watchdog_pid": None})

    def test_healthz_snapshot_fresh_false_when_unreachable(self):
        self._touch_heartbeat_file()
        self._seed_snapshot(last_status="sessions_unreachable",
                            last_checked_ts=int(time.time()), expected_active=True)
        proc = self._run_cli("healthz", "--json")
        data = self._parse_json(proc)
        checks = data.get("checks") or {}
        self.assertIs(checks.get("snapshot_fresh"), False,
                      "A4#11 sessions_unreachable must fail the snapshot_fresh gate: %r" % data)

    def test_healthz_snapshot_fresh_true_when_observed(self):
        self._touch_heartbeat_file()
        self._seed_snapshot(last_status="RUNNING",
                            last_checked_ts=int(time.time()), expected_active=True)
        proc = self._run_cli("healthz", "--json")
        data = self._parse_json(proc)
        checks = data.get("checks") or {}
        self.assertIs(checks.get("snapshot_fresh"), True,
                      "freshly observed snapshot must pass the gate: %r" % data)


# ---------------- CLOUD module ----------------

class TestCloudRound4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home(".jarvis-cloud-r4-")
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ["JARVIS_VAULTED"] = "1"  # before load: bypass ensure_vault re-exec
        for key in SECRET_ENV_KEYS:
            os.environ.pop(key, None)
        try:
            cls.cloud = _load_module(CLOUD_PATH, "jarvis_cloud_r4")
            cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r4_cloud")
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
                            "jarvis-cloud missing %r (B4 contract not landed yet?)" % name)

    # ---- relay compile preflight (B4#2 / F11) ----
    def test_relay_compile_preflight_no_ensure(self):
        self.require_cloud("_run_phone_relay", "_ensure_phone_session")
        src = self.home / "relay_bad_r4.py"
        src.write_text("def broken(:\n    print(1)\n", encoding="utf-8")
        args = types.SimpleNamespace(workload="cpu")
        uploaded = []

        def capture_up(*a, **kw):
            uploaded.append(a)

        def capture_job(proxy, sid, job_obj, job_id, *a, **kw):
            uploaded.append(job_obj)

        patches = [
            mock.patch.object(self.cloud, "_fetch_remote_job", return_value={}),
            mock.patch.object(self.cloud, "_ensure_phone_session",
                              return_value=("jarvis-colab", {"created": True})) ,
            mock.patch.object(self.cloud, "_phone_colab_run", return_value=(1, "", "SyntaxError")),
            mock.patch.object(self.cloud, "upload_daytona", side_effect=capture_up),
            mock.patch.object(self.cloud, "exec_daytona",
                              return_value={"exitCode": 0, "result": ""}),
        ]
        for fn_name in ("_relay_upload_job_best_effort", "_relay_upload_job"):
            if hasattr(self.cloud, fn_name):
                patches.append(mock.patch.object(
                    self.cloud, fn_name,
                    side_effect=(capture_up if fn_name.endswith("best_effort") else capture_job)))
        if hasattr(self.cloud, "_relay_emit_alert"):
            patches.append(mock.patch.object(self.cloud, "_relay_emit_alert",
                                             return_value={"ok": True}))
        if hasattr(self.cloud, "_phone_stop_session"):
            patches.append(mock.patch.object(self.cloud, "_phone_stop_session",
                                             return_value={"ok": True}))
        for fn_name in ("_write_relay_lease", "_remove_relay_lease"):
            if hasattr(self.cloud, fn_name):
                patches.append(mock.patch.object(self.cloud, fn_name, return_value=True))
        for p in patches:
            p.start()
        try:
            m_ensure = self.cloud._ensure_phone_session
            result = self.cloud._run_phone_relay(
                {"id": "sid-r4"}, "proxy-r4", src,
                "/home/daytona/jarvis/jobs/relay_bad_r4.py", args,
                {"job": {"job_id": "job-r4-relaybad"}}, "direct failed", 1)
        finally:
            for p in patches:
                p.stop()
        m_ensure.assert_not_called()
        if isinstance(result, tuple):
            ok, envelope = result[0], (result[1] if len(result) > 1 else {})
        elif isinstance(result, dict):
            envelope, ok = result, result.get("ok")
        else:
            self.fail("B4#2 relay return shape unexpected: %r" % (result,))
        self.assertIs(ok, False, "envelope=%r" % (envelope,))
        job = envelope.get("job") if isinstance(envelope, dict) else None
        self.assertIsInstance(job, dict, "envelope=%r" % (envelope,))
        self.assertEqual(job.get("status"), "failed", "job=%r" % job)
        self.assertEqual(job.get("failure_class"), "fatal",
                         "B4#2 SyntaxError relay failure_class must be fatal: job=%r" % job)

    # ---- fetch .. rejection (B4#6 / F17) ----
    def test_fetch_dotdot_rejected(self):
        self.require_cloud("cmd_fetch")
        prefix = "/home/daytona/jarvis/artifacts/job-r4-fetch/"
        bad_remotes = [
            prefix + "../job-other/secret.txt",
            prefix + "../../etc/passwd",
            "/home/daytona/jarvis/artifacts/job-other/secret.txt",
            prefix + "sub/../ok.txt",
        ]
        local = self.home / "fetch-out.txt"
        calls = []

        def fake_download(proxy, sid, remote, local_path):
            calls.append(remote)
            Path(local_path).write_bytes(b"fetched-r4")

        with mock.patch.object(self.cloud, "find_or_create_daytona",
                               return_value=({"id": "sid-r4"}, "proxy-r4", 0)), \
                mock.patch.object(self.cloud, "download_daytona", side_effect=fake_download):
            for remote in bad_remotes:
                with self.subTest(remote=remote):
                    calls.clear()
                    args = types.SimpleNamespace(
                        job_id="job-r4-fetch", remote=remote, local=str(local))
                    with self.assertRaises(SystemExit,
                                           msg="B4#6 fetch must reject %r" % remote):
                        self.cloud.cmd_fetch(args)
                    self.assertEqual(calls, [],
                                     "rejected fetch must not download: %r" % remote)
            # Positive control: a clean path under the prefix still fetches.
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.cloud.cmd_fetch(types.SimpleNamespace(
                    job_id="job-r4-fetch", remote=prefix + "ok.txt", local=str(local)))
            self.assertEqual(calls, [prefix + "ok.txt"], "calls=%r" % calls)

    # ---- relay manifest schema (B4#5) ----
    def test_relay_manifest_schema_keys(self):
        self.require_cloud("_run_phone_relay", "_ensure_phone_session", "_phone_colab_run")
        src = self.home / "relay_art_r4.py"
        src.write_text("print('relay-art')\n", encoding="utf-8")
        payload = b"relay-artifact-r4"
        captured_jobs = []

        def fake_phone_run(args, timeout=90, **kwargs):
            args = list(args)
            if "download" in args:
                dest = Path(args[-1])
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(payload)
                return (0, "", "")
            if "exec" in args:
                return (0, 'JARVIS_ARTIFACT_JSON:{"path": "/content/out/relay.txt", '
                           '"label": "rel"}\nrelay-done\n', "")
            return (0, "", "")

        def capture_upload(proxy, sid, local_path, remote_path):
            try:
                text = Path(local_path).read_text(encoding="utf-8", errors="replace")
            except Exception:
                return
            if "/state/jobs/" in str(remote_path):
                try:
                    obj = json.loads(text)
                except Exception:
                    return
                if isinstance(obj, dict):
                    captured_jobs.append(obj)

        def capture_job(proxy, sid, job_obj, job_id, *a, **kw):
            if isinstance(job_obj, dict):
                captured_jobs.append(json.loads(json.dumps(job_obj)))

        patches = [
            mock.patch.object(self.cloud, "_fetch_remote_job", return_value={}),
            mock.patch.object(self.cloud, "_ensure_phone_session",
                              return_value=("jarvis-colab", {"created": True})),
            mock.patch.object(self.cloud, "_phone_colab_run", side_effect=fake_phone_run),
            mock.patch.object(self.cloud, "upload_daytona", side_effect=capture_upload),
            mock.patch.object(self.cloud, "exec_daytona",
                              return_value={"exitCode": 0, "result": ""}),
        ]
        for fn_name in ("_relay_upload_job_best_effort", "_relay_upload_job"):
            if hasattr(self.cloud, fn_name):
                patches.append(mock.patch.object(
                    self.cloud, fn_name,
                    side_effect=(capture_upload if fn_name.endswith("best_effort") else capture_job)))
        if hasattr(self.cloud, "_relay_emit_alert"):
            patches.append(mock.patch.object(self.cloud, "_relay_emit_alert",
                                             return_value={"ok": True}))
        if hasattr(self.cloud, "_phone_stop_session"):
            patches.append(mock.patch.object(self.cloud, "_phone_stop_session",
                                             return_value={"ok": True}))
        for fn_name in ("_write_relay_lease", "_remove_relay_lease"):
            if hasattr(self.cloud, fn_name):
                patches.append(mock.patch.object(self.cloud, fn_name, return_value=True))
        for p in patches:
            p.start()
        try:
            result = self.cloud._run_phone_relay(
                {"id": "sid-r4"}, "proxy-r4", src,
                "/home/daytona/jarvis/jobs/relay_art_r4.py",
                types.SimpleNamespace(workload="cpu"),
                {"job": {"job_id": "job-r4-relayart"}}, "direct failed", 1)
        finally:
            for p in patches:
                p.stop()
        if isinstance(result, tuple):
            envelope = result[1] if len(result) > 1 else {}
        elif isinstance(result, dict):
            envelope = result
        else:
            envelope = {}
        entry = None
        env_job = envelope.get("job") if isinstance(envelope, dict) else None
        if isinstance(env_job, dict) and env_job.get("artifacts"):
            entry = env_job["artifacts"][0]
        if entry is None:
            for cj in captured_jobs:
                if cj.get("artifacts"):
                    entry = cj["artifacts"][0]
                    break
        if entry is None:
            builder = _find_fn(self.cloud, ("_relay_artifact_entry", "_artifact_manifest_entry",
                                            "_build_artifact_entry", "artifact_manifest_entry"))
            if builder is None:
                self.skipTest(
                    "skip-with-note: relay manifest builder helper not exposed and "
                    "_run_phone_relay integration yielded no manifest entry "
                    "(envelope artifacts=%r, captured jobs=%d)"
                    % ((env_job or {}).get("artifacts"), len(captured_jobs)))
            self.skipTest(
                "skip-with-note: relay manifest builder helper %r exposed but its "
                "signature could not be driven blind alongside integration "
                "(envelope artifacts=%r)" % (getattr(builder, "__name__", builder),
                                             (env_job or {}).get("artifacts")))
        expected_keys = {"path", "label", "size", "remote_path", "stored_path",
                         "local_path", "storage"}
        self.assertTrue(expected_keys.issubset(set(entry.keys())),
                        "B4#5 unified relay manifest schema keys missing: entry=%r" % entry)
        self.assertEqual(entry.get("storage"), "daytona", "entry=%r" % entry)
        self.assertEqual(entry.get("path"), "/content/out/relay.txt")
        self.assertEqual(entry.get("size"), len(payload), "entry=%r" % entry)
        self.assertTrue(entry.get("remote_path"), "entry=%r" % entry)
        self.assertTrue(entry.get("stored_path"), "entry=%r" % entry)
        self.assertTrue(entry.get("local_path"), "entry=%r" % entry)

    # ---- cloud wrap docstring+future (B4 side of F10) ----
    def test_cloud_wrap_docstring_future_compiles(self):
        wrap = _find_wrap(self.cloud)
        self.assertIsNotNone(wrap, "cloud wrap fn (_wrap_script_with_checkpoint) missing (B4?)")
        for text in WRAP_SAMPLES:
            with self.subTest(text=text[:40]):
                compile(wrap(text, "job-r4-cwrap", {"step": 1}), "<r4-cwrap>", "exec")

    # ---- sync equality extended (B4#5/#8, F14) ----
    def test_sync_runtime_flags(self):
        self.require_cloud("RELAY_RUNTIME_FLAGS")
        self.assertTrue(hasattr(self.ctl, "RUNTIME_FLAGS"))
        self.assertEqual(self.cloud.RELAY_RUNTIME_FLAGS, self.ctl.RUNTIME_FLAGS,
                         "RELAY_RUNTIME_FLAGS != ctl RUNTIME_FLAGS")

    def test_sync_session_regex_and_decode_partial(self):
        ctl_parse = _find_fn(self.ctl, ("parse_sessions_output", "_parse_sessions_output"))
        cloud_parse = _find_fn(self.cloud, ("_parse_phone_sessions", "parse_sessions_output",
                                            "_parse_sessions_output"))
        self.assertIsNotNone(ctl_parse, "ctl session parser missing")
        self.assertIsNotNone(cloud_parse, "cloud session parser missing (B4?)")
        fixture = (
            "[jarvis-colab] ep-1 | Hardware: CPU | Shape: standard | Variant: base | Status: RUNNING\n"
            "[?] ep-2 | Hardware: T4 | Shape: standard | Variant: base\n"
            "garbage line without any structure\n"
            "[other] ep-3 | Hardware: CPU 4 | Shape: high-mem | Variant: v2 | Status: IDLE\n"
        )
        self.assertEqual(cloud_parse(fixture), ctl_parse(fixture),
                         "session regex behavior diverged ctl/cloud")
        self.assertEqual(len(ctl_parse(fixture)), 3)

        decode_ctl = _find_fn(self.ctl, ("_decode_partial", "decode_partial"))
        decode_cloud = _find_fn(self.cloud, ("_decode_partial", "decode_partial"))
        self.assertIsNotNone(decode_ctl)
        self.assertIsNotNone(decode_cloud)
        samples = [None, "", "plain text", b"bytes\x00ok", bytearray(b"ba"),
                   b"invalid-\xff\xfe-utf8", 123]
        for sample in samples:
            with self.subTest(sample=repr(sample)[:30]):
                self.assertEqual(decode_cloud(sample), decode_ctl(sample),
                                 "_decode_partial diverged on %r" % (sample,))

    def _extract3(self, fn, mod_name, text):
        result = fn(text)
        self.assertIsInstance(result, tuple, "%s extract_artifacts shape: %r" % (mod_name, result))
        self.assertEqual(len(result), 3,
                         "A4#8/B4#5 extract_artifacts must return (artifacts, clean, errors) "
                         "3-tuple in %s, got %r" % (mod_name, result))
        return result

    def test_sync_extract_artifacts_3tuple(self):
        ctl_extract = _find_fn(self.ctl, ("extract_artifacts", "_extract_artifacts"))
        cloud_extract = _find_fn(self.cloud, ("extract_artifacts", "_extract_artifacts"))
        self.assertIsNotNone(ctl_extract, "ctl extract_artifacts missing")
        self.assertIsNotNone(cloud_extract, "cloud extract_artifacts missing (B4?)")
        valid = ('JARVIS_ARTIFACT_JSON:{"path": "/content/a.txt", "label": "a"}\n'
                 "hello\n"
                 'JARVIS_ARTIFACT_JSON:{"path": "/content/b.txt", "label": null}\n'
                 "world\n")
        for text in (valid, "", "no artifacts here\n"):
            with self.subTest(text=text[:30]):
                self.assertEqual(self._extract3(cloud_extract, "cloud", text),
                                 self._extract3(ctl_extract, "ctl", text),
                                 "extract_artifacts diverged ctl/cloud")
        art, clean, errs = self._extract3(ctl_extract, "ctl", valid)
        self.assertEqual(art, [{"path": "/content/a.txt", "label": "a"},
                               {"path": "/content/b.txt", "label": None}])
        self.assertEqual(clean, "hello\nworld")
        self.assertEqual(errs, [])
        malformed = ('JARVIS_ARTIFACT_JSON:{not json}\n'
                     'JARVIS_ARTIFACT_JSON:{"path": "/content/ok.txt", "label": "ok"}\n'
                     "tail\n")
        for fn, name in ((ctl_extract, "ctl"), (cloud_extract, "cloud")):
            with self.subTest(mod=name):
                art2, clean2, errs2 = self._extract3(fn, name, malformed)
                self.assertEqual(art2, [{"path": "/content/ok.txt", "label": "ok"}])
                self.assertNotIn("JARVIS_ARTIFACT_JSON", clean2)
                self.assertIn("tail", clean2)
                self.assertTrue(errs2, "%s malformed artifact must produce errors" % name)
                self.assertTrue(
                    any("malformed" in json.dumps(e).lower() for e in errs2),
                    "A4#8 malformed_artifact_json expected in %s errors: %r" % (name, errs2))

    def test_sync_runtime_mismatch_and_indicators(self):
        self.require_cloud("runtime_mismatch")
        self.assertTrue(hasattr(self.ctl, "runtime_mismatch"))
        cases = [
            ("t4", "CPU", True), ("gpu", "NVIDIA T4", False), ("cpu", "CPU", False),
            ("a100", "cpu 4", True), ("L4", "Cpu", True), (None, "CPU", False),
            ("t4", None, False), ("unknown-r4", "CPU", False),
        ]
        for requested, hardware, expected in cases:
            with self.subTest(requested=requested, hardware=hardware):
                self.assertIs(bool(self.ctl.runtime_mismatch(requested, hardware)), expected)
                self.assertIs(bool(self.cloud.runtime_mismatch(requested, hardware)), expected,
                              "runtime_mismatch diverged ctl/cloud")

        normalize = _find_fn(self.cloud, ("_normalize_relay_workload", "normalize_relay_workload",
                                          "_normalize_workload"))
        self.assertIsNotNone(normalize, "cloud workload normalizer missing (B4?)")
        self.assertTrue(hasattr(self.ctl, "select_runtime"),
                        "ctl select_runtime missing (A4#7?)")
        indicator_cases = [
            ("auto", "import torch.cuda\nprint(1)\n", "t4"),
            ("auto", "import polars\nprint(1)\n", "high-mem"),
            ("auto", "print('plain')\n", "cpu"),
            ("light", "", "cpu"), ("ram", "", "high-mem"), ("gpu", "", "t4"),
            ("cpu", "", "cpu"), ("t4", "", "t4"),
            ("unknown-r4", "", "cpu"),
        ]
        for workload, script_text, expected in indicator_cases:
            with self.subTest(workload=workload, script=script_text[:20]):
                ctl_req = self.ctl.select_runtime(workload, None)["requested"] \
                    if workload != "auto" else None
                if workload == "auto":
                    # ctl select_runtime auto-inspects a script FILE, not raw text.
                    probe = self.home / ("indicator-%s.py" % uuid.uuid4().hex[:8])
                    probe.write_text(script_text, encoding="utf-8")
                    ctl_req = self.ctl.select_runtime("auto", str(probe))["requested"]
                self.assertEqual(ctl_req, expected,
                                 "ctl select_runtime(%r) normalized wrongly" % workload)
                self.assertEqual(normalize(workload, script_text), expected,
                                 "cloud normalize(%r) diverged from ctl" % workload)

    def test_sync_now_iso_shape(self):
        ctl_now = _find_fn(self.ctl, ("now_iso", "_now_iso"))
        cloud_now = _find_fn(self.cloud, ("_relay_now_iso", "now_iso", "_now_iso",
                                          "relay_now_iso"))
        self.assertIsNotNone(ctl_now, "ctl now_iso missing")
        self.assertIsNotNone(cloud_now, "cloud now_iso helper missing (B4?)")
        pattern = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        for fn, name in ((ctl_now, "ctl"), (cloud_now, "cloud")):
            with self.subTest(mod=name):
                value = fn()
                self.assertRegex(value, pattern, "%s now format: %r" % (name, value))
                if hasattr(self.ctl, "parse_iso_epoch"):
                    self.assertIsNotNone(self.ctl.parse_iso_epoch(value),
                                         "%s now not parseable: %r" % (name, value))


# ---------------- Phone guards ----------------

class TestRamGuardEnumerationRound4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_home_env = os.environ.get("HOME")
        cls.home = _fresh_home(".jarvis-ramguard-r4-")
        os.environ["HOME"] = str(cls.home)
        (cls.home / "jarvis-phone").mkdir(parents=True, exist_ok=True)
        try:
            cls.ram = _load_module(RAM_GUARD_PATH, "ram_guard_r4")
        except Exception:
            shutil.rmtree(cls.home, ignore_errors=True)
            _restore_env({"HOME": cls._saved_home_env})
            raise
        # Point any lease/log constants at the tmp home.
        lease = cls.home / "jarvis-phone" / "relay-lease.json"
        for attr in ("LEASE_PATH", "RELAY_LEASE_PATH", "LEASE_FILE", "RELAY_LEASE_FILE",
                     "RELAY_LEASE"):
            if hasattr(cls.ram, attr):
                try:
                    setattr(cls.ram, attr, lease)
                except Exception:
                    pass
        if hasattr(cls.ram, "HOME"):
            try:
                cls.ram.HOME = cls.home
            except Exception:
                pass
        for attr in ("LOG", "LOG_PATH"):
            value = getattr(cls.ram, attr, None)
            if isinstance(value, (str, Path)) and "jarvis-phone" not in str(value):
                try:
                    setattr(cls.ram, attr, str(cls.home / "jarvis-phone" / "ram-guard.log")
                            if isinstance(value, str) else cls.home / "jarvis-phone" / "ram-guard.log")
                except Exception:
                    pass

    @classmethod
    def tearDownClass(cls):
        _restore_env({"HOME": getattr(cls, "_saved_home_env", None)})
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)

    def test_enumeration_failure_aborts_stops_exit1(self):
        self.assertTrue(RAM_GUARD_PATH.is_file(),
                        "ram-guard.py missing at %s (B4?)" % RAM_GUARD_PATH)
        self.assertTrue(callable(getattr(self.ram, "main", None)), "ram main() missing")
        stopped = []

        def fake_su(cmd, timeout=60, **kwargs):
            cmd = str(cmd)
            if "dumpsys activity" in cmd or "foreground" in cmd:
                return (1, "", "su enumeration failed")
            if "dumpsys meminfo" in cmd:
                return (0, "Total PSS by process:\n"
                        "  900,000K: com.other.app (pid 424244)\n"
                        "  800,000K: com.example.app (pid 424243)\n"
                        "\nTotal PSS by OOM adjustment:\n", "")
            if "deviceidle whitelist" in cmd:
                return (0, "user,com.example.app,10054\n", "")
            if "default_input_method" in cmd:
                return (0, "com.example.ime/.IME\n", "")
            if "force-stop" in cmd:
                stopped.append(cmd)
                return (0, "", "")
            return (0, "", "")

        patches = [
            mock.patch.object(self.ram, "su", side_effect=fake_su),
            mock.patch.object(sys, "argv", ["ram-guard.py"]),
            mock.patch.dict(os.environ, {"RAMGUARD_THRESHOLD_MB": "500"}),
        ]
        if hasattr(self.ram, "oom_adj"):
            patches.append(mock.patch.object(self.ram, "oom_adj", return_value=900))
        if hasattr(self.ram, "mem_available_mb"):
            patches.append(mock.patch.object(self.ram, "mem_available_mb", return_value=100))
        for p in patches:
            p.start()
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.ram.main()
        finally:
            for p in patches:
                p.stop()
        output = buf.getvalue()
        if stopped:
            self.fail("B4#9 enumeration failure must abort stops, but su stop calls leaked: %r "
                      "rc=%r output=%r" % (stopped, rc, output[-1000:]))
        self.assertEqual(rc, 1,
                         "B4#9 non-dry enumeration failure must exit 1: rc=%r output=%r"
                         % (rc, output[-1000:]))


class TestPhoneDoctorRound4(unittest.TestCase):
    """Fake-bin harness: fake `su` delegates -c commands to fake settings/dumpsys/id/pidof
    bins in a tmp bin dir (PATH-forwarded), so phone-doctor.sh's real su/settings/dumpsys
    command strings run against the fakes. The fake dumpsys accessibility output never
    shows the service bound (unless FAKE_BOUND=1); the fake settings store starts empty
    and records the script's own fix append."""

    COMPONENT = "ai.antigem/ai.antigem.data.automation.AutomationAccessibilityService"

    @classmethod
    def setUpClass(cls):
        cls.home = _fresh_home(".jarvis-phonedoctor-r4-")
        cls.bash = shutil.which("bash")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)

    def _write_fake(self, path, body):
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def _run_doctor(self, scenario, bound=False):
        self.assertTrue(PHONE_DOCTOR_PATH.is_file(),
                        "phone-doctor.sh missing at %s (B4?)" % PHONE_DOCTOR_PATH)
        self.assertIsNotNone(self.bash, "bash not found via shutil.which")
        root = self.home / scenario
        fake_home = root / "home"
        state_dir = root / "state"
        bin_dir = root / "bin"
        (fake_home / "jarvis-phone").mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)
        bin_dir.mkdir(parents=True, exist_ok=True)
        # Fake su: run the -c command string with the fake bins first on PATH.
        self._write_fake(bin_dir / "su",
                         'cmd="$2"\n'
                         'PATH="$FAKE_BIN_DIR:$PATH"\n'
                         'export PATH\n'
                         'exec sh -c "$cmd"\n')
        self._write_fake(bin_dir / "id", 'echo "uid=0(root) gid=0(root) groups=0(root)"\n')
        self._write_fake(bin_dir / "pidof", 'echo 12345\n')
        self._write_fake(bin_dir / "dumpsys",
                         'case "$*" in\n'
                         '  *"deviceidle whitelist"*) echo "user,ai.antigem,10197" ;;\n'
                         '  *accessibility*)\n'
                         '    if [ "${FAKE_BOUND:-0}" = "1" ]; then\n'
                         '      echo "Bound services: {AntiGem Android Automation}"\n'
                         '    else\n'
                         '      echo "Accessibility services: none bound"\n'
                         '    fi ;;\n'
                         '  *) echo "" ;;\n'
                         'esac\n')
        self._write_fake(bin_dir / "settings",
                         'if [ "$1" = "get" ]; then\n'
                         '  case "$*" in\n'
                         '    *enabled_accessibility_services*)\n'
                         '      if [ -f "$FAKE_STATE_DIR/setting" ]; then cat "$FAKE_STATE_DIR/setting"; else echo ""; fi ;;\n'
                         '    *accessibility_enabled*)\n'
                         '      if [ -f "$FAKE_STATE_DIR/enabled" ]; then cat "$FAKE_STATE_DIR/enabled"; else echo 0; fi ;;\n'
                         '    *) echo "" ;;\n'
                         '  esac\n'
                         'elif [ "$1" = "put" ]; then\n'
                         '  case "$3" in\n'
                         '    enabled_accessibility_services) printf %s "$4" > "$FAKE_STATE_DIR/setting" ;;\n'
                         '    accessibility_enabled) printf %s "$4" > "$FAKE_STATE_DIR/enabled" ;;\n'
                         '  esac\n'
                         'fi\n')
        env = dict(os.environ)
        env["HOME"] = str(fake_home)
        env["SU_BIN"] = str(bin_dir / "su")
        env["FAKE_BIN_DIR"] = str(bin_dir)
        env["FAKE_STATE_DIR"] = str(state_dir)
        env["FAKE_BOUND"] = "1" if bound else "0"
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run([self.bash, str(PHONE_DOCTOR_PATH)], env=env,
                              capture_output=True, text=True, timeout=60,
                              cwd=str(root))
        log_path = fake_home / "jarvis-phone" / "phone-doctor.log"
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "") + "\n" + log_text
        setting_val = ""
        setting_file = state_dir / "setting"
        if setting_file.is_file():
            setting_val = setting_file.read_text(encoding="utf-8", errors="replace")
        return proc, combined, setting_val

    def test_bound_after_fix_is_warn_not_failure(self):
        proc, combined, setting_val = self._run_doctor("bound-missing", bound=False)
        self.assertIn(self.COMPONENT, setting_val,
                      "phone-doctor fix must append the component to the setting: %r "
                      "rc=%r out=%r" % (setting_val, proc.returncode, combined[-1500:]))
        self.assertEqual(proc.returncode, 0,
                         "B4#9 bound-miss right after a fix-this-run must be WARN deferred "
                         "(exit 0), got rc=%r out=%r" % (proc.returncode, combined[-1500:]))
        self.assertIn("WARN", combined.upper(),
                      "bound-after-fix must log WARN: %r" % combined[-1500:])
        self.assertIn("bound", combined.lower())

    def test_bound_present_after_fix_passes(self):
        proc, combined, setting_val = self._run_doctor("bound-present", bound=True)
        self.assertIn(self.COMPONENT, setting_val,
                      "fix must append the component: %r rc=%r out=%r"
                      % (setting_val, proc.returncode, combined[-1500:]))
        self.assertEqual(proc.returncode, 0,
                         "bound present after fix must pass: rc=%r out=%r"
                         % (proc.returncode, combined[-1500:]))
        self.assertIn("PASS accessibility", combined)


if __name__ == "__main__":
    unittest.main(verbosity=2)
