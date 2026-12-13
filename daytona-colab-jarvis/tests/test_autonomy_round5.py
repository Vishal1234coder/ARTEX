"""Offline Round-5 (EGM round-3 fix wave) tests: jarvis-ctl doctor + jarvis-cloud briefing.

Contract: A5 (jarvis-ctl CTL_VERSION 2.2.0, doctor suggestions keyed to
never_auto_stop_daytona / dead-man ping) and B5 (jarvis-cloud
summarize_briefing + cmd_briefing). Fully offline: the only
JARVIS_DEADMAN_PING_URL set is a loopback bogus URL and doctor must not ping
it (it only checks configurability from the env).
Isolation pattern copied from rounds 3-4: fresh mkdtemp JARVIS_HOME /
XDG_CONFIG_HOME under $HOME per class, env set BEFORE SourceFileLoader load,
restored + rmtree in tearDownClass; fake keyring files for auth-ready doctor
runs; subprocess CLI via sys.executable on the ctl file; jarvis-cloud loaded
with JARVIS_VAULTED=1 before load (bypasses ensure_vault re-exec).
Failures here may be missing-feature (A5/B5 not landed yet) vs logic --
assertion messages name the missing contract surface.

Fixture note (lead correction, verified in repo code): jarvis-ctl
load_config tolerates the legacy ``default_runtime`` key silently (it is
excluded from unknown-key errors), so the doctor tests below use a
genuinely unknown key (``bogus_key_xyz``) to trigger "Fix config errors",
plus a dedicated case asserting ``default_runtime`` alone is tolerated.
This is the R4 behaviour not yet deployed on the live host, where the
still-running R3 code reports it as an unknown key.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
CTL_PATH = BASE / "daytona" / "bin" / "jarvis-ctl"
CLOUD_PATH = BASE / "bin" / "jarvis-cloud"
_ORIG_HOME = Path.home()

ENV_KEYS = (
    "JARVIS_HOME", "XDG_CONFIG_HOME", "JARVIS_COLAB_BIN", "JARVIS_VAULTED",
    "HOME", "JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)
SECRET_ENV_KEYS = (
    "JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)

DEADMAN_LOOPBACK_URL = "http://127.0.0.1:9/x"

EXPECTED_TOP_KEYS = {
    "verdict", "ready", "ctl_version", "heartbeat", "stuck_jobs",
    "failed_jobs", "jobs", "recent_alerts", "lessons_count",
    "config_errors", "suggestions", "errors",
}
EXPECTED_HEARTBEAT_KEYS = {"present", "stale", "age_sec", "deadman_ping_configured"}
EXPECTED_JOBS_KEYS = {"total", "running", "completed", "failed"}


def _fresh_home(prefix=".jarvis-autonomy-r5-"):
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


def _restore_env(saved):
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _parse_json_text(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        start = text.find("{")
        if start >= 0:
            try:
                return json.loads(text[start:])
            except Exception:
                return None
    return None


# ---------------- CTL (in-process + subprocess CLI) ----------------

class _CtlRound5TestCase(unittest.TestCase):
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
            cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r5")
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
                "jarvis-ctl missing %r (A5 contract not landed yet?)" % name)

    def _write_config(self, cfg):
        path = Path(self.ctl.CONFIG_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg), encoding="utf-8")
        return path

    def _cli_env(self, extra_env=None):
        env = dict(os.environ)
        env["JARVIS_HOME"] = str(self.home)
        env["XDG_CONFIG_HOME"] = str(self.home)
        env["JARVIS_COLAB_BIN"] = "/bin/false"
        env.pop("JARVIS_VAULTED", None)
        for key in SECRET_ENV_KEYS:
            env.pop(key, None)
        if extra_env:
            env.update(extra_env)
        return env

    def _run_cli(self, *args, extra_env=None):
        return subprocess.run([sys.executable, str(CTL_PATH), *args],
                              env=self._cli_env(extra_env), capture_output=True,
                              text=True, timeout=60)

    def _parse_json(self, proc):
        for stream in (proc.stdout, proc.stderr):
            data = _parse_json_text(stream)
            if data is not None:
                return data
        self.fail("no JSON in stdout=%r stderr=%r" % (proc.stdout[:500], proc.stderr[:500]))

    def _doctor(self, extra_env=None):
        proc = self._run_cli("doctor", "--json", extra_env=extra_env)
        self.assertIn(proc.returncode, (0, 1),
                      "doctor rc=%r out=%r err=%r" % (proc.returncode, proc.stdout, proc.stderr))
        return self._parse_json(proc)


class TestCtlVersionRound5(_CtlRound5TestCase):
    def test_ctl_version_constant(self):
        self.require("CTL_VERSION")
        self.assertEqual(self.ctl.CTL_VERSION, "2.3.0",
                         "CTL_VERSION must be 2.3.0 (R7 bump), got %r" % getattr(self.ctl, "CTL_VERSION", None))


class TestDoctorSuggestionsRound5(_CtlRound5TestCase):
    AUTH_READY = True

    def test_doctor_unknown_key_and_deadman_suggestions(self):
        # Genuinely unknown key (default_runtime is tolerated since R4) +
        # never_auto_stop_daytona=true, deadman env unset.
        self._write_config({
            "bogus_key_xyz": 1,
            "never_auto_stop_daytona": True,
        })
        data = self._doctor()
        suggestions = [str(s) for s in data.get("suggestions") or []]
        config_errors = [str(e) for e in
                         (data.get("checks") or {}).get("config_errors") or []]
        self.assertTrue(any("bogus_key_xyz" in e for e in config_errors),
                        "fixture key must be a real config error: checks=%r"
                        % (data.get("checks"),))
        self.assertTrue(any("Fix config errors" in s for s in suggestions),
                        "A5 doctor must suggest fixing config errors: %r" % suggestions)
        self.assertTrue(any("dead-man ping is not configured" in s for s in suggestions),
                        "A5 doctor must suggest configuring dead-man ping when unset: %r"
                        % suggestions)
        self.assertFalse(any("Set never_auto_stop_daytona=true" in s for s in suggestions),
                         "A5: never_auto_stop_daytona=true must not trigger its suggestion "
                         "(even when config_ok fails for another reason): %r" % suggestions)

    def test_doctor_deadman_loopback_configured_silences_suggestion(self):
        self._write_config({
            "bogus_key_xyz": 1,
            "never_auto_stop_daytona": True,
        })
        # Loopback bogus URL only: doctor must treat it as configured from the
        # env value alone and must not ping it (fully offline test).
        data = self._doctor(extra_env={"JARVIS_DEADMAN_PING_URL": DEADMAN_LOOPBACK_URL})
        suggestions = [str(s) for s in data.get("suggestions") or []]
        self.assertFalse(any("dead-man ping is not configured" in s for s in suggestions),
                         "dead-man suggestion must be absent when env is set: %r" % suggestions)
        self.assertTrue(any("Fix config errors" in s for s in suggestions),
                        "unknown-key suggestion must remain: %r" % suggestions)
        self.assertFalse(any("Set never_auto_stop_daytona=true" in s for s in suggestions),
                         "never_auto_stop suggestion must stay absent: %r" % suggestions)

    def test_doctor_default_runtime_legacy_key_tolerated(self):
        # Legacy live configs carry default_runtime; R4 load_config tolerates
        # it silently, so it must not surface as an unknown-key error.
        self._write_config({
            "default_runtime": "cpu",
            "never_auto_stop_daytona": True,
        })
        data = self._doctor(extra_env={"JARVIS_DEADMAN_PING_URL": DEADMAN_LOOPBACK_URL})
        config_errors = [str(e) for e in
                         (data.get("checks") or {}).get("config_errors") or []]
        self.assertFalse(
            any("default_runtime" in e and "unknown" in e for e in config_errors),
            "legacy default_runtime must be tolerated (no unknown-key error): %r"
            % config_errors)
        suggestions = [str(s) for s in data.get("suggestions") or []]
        self.assertFalse(any("dead-man ping is not configured" in s for s in suggestions),
                         "dead-man env is set here, suggestion must be absent: %r"
                        % suggestions)


# ---------------- CLOUD fixtures (real ctl payload shapes) ----------------

def _doctor_fixture(**over_checks):
    """cmd_doctor payload shape: {verdict, checks{heartbeat, lessons,
    stuck_jobs, failed_jobs, config_errors, ...}, suggestions, ctl_version}."""
    checks = {
        "auth_ready": True,
        "state_writable": True,
        "config_ok": False,
        "mem_ok": True,
        "disk_ok": True,
        "profile_config_ok": False,
        "watchdog_alive": True,
        "snapshot_fresh": True,
        "heartbeat": {
            "present": False, "stale": True, "age_sec": 999,
            "threshold_sec": 180, "heartbeat": {},
            "deadman_ping_configured": False, "ctl_version": "2.2.0",
        },
        "lessons": {"count": 3, "recent": [{"kind": "note", "text": "doctor-lesson"}]},
        "stuck_jobs": ["job-doctor-stuck"],
        "stuck_count": 1,
        "failed_jobs": 4,
        "config_errors": ["unknown config key: 'bogus_key_xyz'"],
        "snapshot": {"last_status": "RUNNING", "expected_active": True},
        "history": {"total": 10, "completed": 5, "failed": 4, "cancelled": 1},
    }
    checks.update(over_checks)
    return {
        "verdict": "degraded",
        "checks": checks,
        "suggestions": [
            "Fix config errors: unknown config key: 'bogus_key_xyz'",
            "dead-man ping is not configured; set JARVIS_DEADMAN_PING_URL",
        ],
        "ctl_version": "2.2.0",
    }


def _healthz_fixture(ready=False):
    """cmd_healthz payload shape: {checks{bools}, ready, ctl_version}."""
    return {
        "checks": {
            "state_writable": True,
            "config_ok": ready,
            "auth_ready": True,
            "heartbeat_fresh": ready,
            "disk_ok": True,
            "mem_ok": True,
            "watchdog_alive": True,
            "snapshot_fresh": True,
        },
        "ready": ready,
        "ctl_version": "2.2.0",
    }


def _status_alerts():
    return [
        {"ts": "2026-12-12T00:00:01Z", "kind": "KIND1", "message": "first", "level": "info"},
        {"ts": "2026-12-12T00:00:02Z", "kind": "KIND2", "message": "second", "level": "warn"},
        {"ts": "2026-12-12T00:00:03Z", "kind": "KIND3", "message": "third", "level": "error", "extra": "x"},
        {"ts": "2026-12-12T00:00:04Z", "kind": "KIND4", "message": "fourth", "level": "info"},
    ]


def _status_fixture(**over):
    """cmd_status --json payload shape (ctl), incl. jobs_summary,
    recent_alerts, heartbeat, lessons_summary, stuck_jobs."""
    payload = {
        "ts": "2026-12-12T00:00:04Z",
        "ctl_version": "2.2.0",
        "daytona": {"hostname": "jarvis-host", "mem_avail_mb": 4096},
        "colab_auth": {"ready": True, "provider": "fake"},
        "colab_snapshot": {"session_name": "jarvis-colab", "expected_active": True,
                           "runtime_actual": "cpu", "last_status": "RUNNING"},
        "colab_live_sessions": [],
        "jobs_summary": {
            "total": 10, "running": 2, "completed": 5, "failed": 9,
            "recent": [{"job_id": "job-status-1", "status": "running",
                        "workload": "cpu", "checkpoint": {}}],
        },
        "recent_alerts": _status_alerts(),
        "heartbeat": {
            "present": True, "stale": False, "age_sec": 12,
            "threshold_sec": 180, "heartbeat": {"epoch": 1780000000},
            "deadman_ping_configured": True, "ctl_version": "2.2.0",
        },
        "lessons_summary": {"count": 7, "recent": [{"kind": "note", "text": "status-lesson"}]},
        "stuck_jobs": ["job-status-stuck"],
    }
    payload.update(over)
    return payload


# ---------------- CLOUD summarize_briefing / cmd_briefing ----------------

class _CloudRound5TestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home(".jarvis-cloud-r5-")
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ["JARVIS_VAULTED"] = "1"  # before load: bypass ensure_vault re-exec
        for key in SECRET_ENV_KEYS:
            os.environ.pop(key, None)
        try:
            cls.cloud = _load_module(CLOUD_PATH, "jarvis_cloud_r5")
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
                            "jarvis-cloud missing %r (B5 contract not landed yet?)" % name)

    def _assert_summary_shape(self, result, allow_r6_quota=False):
        self.assertIsInstance(result, dict, "summary must be a dict: %r" % (result,))
        expected_keys = set(EXPECTED_TOP_KEYS)
        if allow_r6_quota:
            # Round 6 (B6): cmd_briefing attaches phone Colab quota fields.
            expected_keys |= {"quota", "phone_sessions"}
        self.assertEqual(set(result.keys()), expected_keys,
                         "summary keys must be exactly the contract set: %r" % (result,))
        self.assertIsInstance(result.get("heartbeat"), dict,
                              "heartbeat must be a dict: %r" % (result,))
        self.assertEqual(set(result["heartbeat"].keys()), EXPECTED_HEARTBEAT_KEYS,
                         "heartbeat keys: %r" % (result["heartbeat"],))
        self.assertIsInstance(result.get("jobs"), dict, "jobs must be a dict: %r" % (result,))
        self.assertEqual(set(result["jobs"].keys()), EXPECTED_JOBS_KEYS,
                         "jobs keys: %r" % (result["jobs"],))


class TestSummarizeBriefingRound5(_CloudRound5TestCase):
    def test_summarize_full_fixtures_precedence(self):
        self.require_cloud("summarize_briefing")
        doctor = _doctor_fixture()
        healthz = _healthz_fixture(ready=False)
        status = _status_fixture()
        result = self.cloud.summarize_briefing(doctor, healthz, status)
        self._assert_summary_shape(result)
        self.assertEqual(result["verdict"], "degraded", "summary=%r" % (result,))
        self.assertIs(result["ready"], False, "summary=%r" % (result,))
        self.assertEqual(result["ctl_version"], "2.2.0", "summary=%r" % (result,))
        # status.heartbeat wins over doctor.checks.heartbeat.
        self.assertEqual(result["heartbeat"], {
            "present": True, "stale": False, "age_sec": 12,
            "deadman_ping_configured": True,
        }, "status heartbeat must win: %r" % (result,))
        # status.stuck_jobs wins over doctor.checks.stuck_jobs.
        self.assertEqual(result["stuck_jobs"], ["job-status-stuck"],
                         "summary=%r" % (result,))
        # doctor.checks.failed_jobs wins over status.jobs_summary.failed (9).
        self.assertEqual(result["failed_jobs"], 4, "summary=%r" % (result,))
        self.assertEqual(result["jobs"], {
            "total": 10, "running": 2, "completed": 5, "failed": 9,
        }, "jobs must come from status.jobs_summary: %r" % (result,))
        # status.lessons_summary.count wins over doctor.checks.lessons.count (3).
        self.assertEqual(result["lessons_count"], 7, "summary=%r" % (result,))
        self.assertEqual(result["config_errors"],
                         ["unknown config key: 'bogus_key_xyz'"], "summary=%r" % (result,))
        self.assertEqual(result["suggestions"], doctor["suggestions"],
                         "summary=%r" % (result,))
        self.assertEqual(result["errors"], [], "summary=%r" % (result,))

    def test_summarize_recent_alerts_capped_last3_ts_kind_only(self):
        self.require_cloud("summarize_briefing")
        status = _status_fixture()
        self.assertEqual(len(status["recent_alerts"]), 4, "fixture must seed 4 alerts")
        result = self.cloud.summarize_briefing(
            _doctor_fixture(), _healthz_fixture(ready=False), status)
        self._assert_summary_shape(result)
        alerts = result["recent_alerts"]
        self.assertEqual(len(alerts), 3,
                         "recent_alerts must be capped at last 3: %r" % (alerts,))
        for alert in alerts:
            self.assertEqual(set(alert.keys()), {"ts", "kind"},
                             "alerts must carry only ts+kind keys: %r" % (alert,))
        self.assertEqual(alerts, [
            {"ts": "2026-12-12T00:00:02Z", "kind": "KIND2"},
            {"ts": "2026-12-12T00:00:03Z", "kind": "KIND3"},
            {"ts": "2026-12-12T00:00:04Z", "kind": "KIND4"},
        ], "alerts=%r" % (alerts,))

    def test_summarize_fallbacks_empty_status(self):
        self.require_cloud("summarize_briefing")
        result = self.cloud.summarize_briefing(
            _doctor_fixture(), _healthz_fixture(ready=False), {})
        self._assert_summary_shape(result)
        # Empty status -> doctor.checks values.
        self.assertEqual(result["heartbeat"], {
            "present": False, "stale": True, "age_sec": 999,
            "deadman_ping_configured": False,
        }, "doctor heartbeat must be the fallback: %r" % (result,))
        self.assertEqual(result["lessons_count"], 3,
                         "doctor lessons.count must be the fallback: %r" % (result,))
        self.assertEqual(result["stuck_jobs"], ["job-doctor-stuck"],
                         "doctor stuck_jobs must be the fallback: %r" % (result,))
        self.assertEqual(result["failed_jobs"], 4, "summary=%r" % (result,))
        self.assertEqual(result["recent_alerts"], [], "summary=%r" % (result,))
        for key, value in result["jobs"].items():
            self.assertIsInstance(value, int, "jobs[%r]=%r" % (key, value))

    def test_summarize_failed_jobs_and_config_errors_fallbacks(self):
        self.require_cloud("summarize_briefing")
        doctor = _doctor_fixture()
        # Drop the doctor-side sources entirely.
        del doctor["checks"]["failed_jobs"]
        del doctor["checks"]["config_errors"]
        result = self.cloud.summarize_briefing(
            doctor, _healthz_fixture(ready=True), _status_fixture())
        self._assert_summary_shape(result)
        self.assertEqual(result["failed_jobs"], 9,
                         "failed_jobs must fall back to status.jobs_summary.failed: %r"
                         % (result,))
        self.assertEqual(result["config_errors"], [],
                         "config_errors must fall back to []: %r" % (result,))

    def test_summarize_non_dict_inputs_no_raise_keys_present(self):
        self.require_cloud("summarize_briefing")
        triples = [
            (None, None, None),
            ([], [], []),
            (None, {}, []),
            ("bad", 123, []),
        ]
        for doctor, healthz, status in triples:
            with self.subTest(doctor=repr(doctor), healthz=repr(healthz),
                              status=repr(status)):
                result = self.cloud.summarize_briefing(doctor, healthz, status)
                self._assert_summary_shape(result)
                self.assertTrue(result["errors"],
                                "non-dict inputs must populate errors: %r" % (result,))
        # All-empty dicts: still no raise and the full key set present.
        result = self.cloud.summarize_briefing({}, {}, {})
        self._assert_summary_shape(result)


class TestCmdBriefingRound5(_CloudRound5TestCase):
    def _run_briefing(self, doctor, healthz, status, json_mode=True,
                      missing_exit_for=None):
        self.require_cloud("cmd_briefing", "find_or_create_daytona", "exec_daytona")
        find_calls = []
        exec_calls = []

        def fake_find(*args, **kwargs):
            find_calls.append((args, kwargs))
            return ({"id": "sid-r5", "name": "jarvis-host", "state": "started"},
                    "proxy-r5", 1)

        def fake_exec(proxy, sid, cmd, timeout=120, **kwargs):
            exec_calls.append({"proxy": proxy, "sid": sid, "cmd": cmd,
                               "timeout": timeout, "kwargs": kwargs})
            if "doctor --json" in cmd:
                payload, label = doctor, "doctor"
            elif "healthz --json" in cmd:
                payload, label = healthz, "healthz"
            elif "status --json" in cmd:
                payload, label = status, "status"
            else:
                payload, label = {}, "unknown"
            result = {"result": json.dumps(payload), "exitCode": 0, "rtt_ms": 1}
            if label == missing_exit_for:
                del result["exitCode"]
            return result

        buf = io.StringIO()
        exit_code = None
        returned = None
        with mock.patch.object(self.cloud, "find_or_create_daytona",
                               side_effect=fake_find), \
                mock.patch.object(self.cloud, "exec_daytona", side_effect=fake_exec), \
                mock.patch.object(self.cloud, "local_colab_usage_and_sessions",
                                  return_value={"usage": "QUOTA-MOCK", "sessions": []}):
            with contextlib.redirect_stdout(buf):
                try:
                    returned = self.cloud.cmd_briefing(
                        types.SimpleNamespace(json=json_mode))
                except SystemExit as exc:
                    exit_code = exc.code
        return {
            "stdout": buf.getvalue(), "exit_code": exit_code, "returned": returned,
            "find_calls": find_calls, "exec_calls": exec_calls,
        }

    def _assert_find_and_exec_calls(self, run):
        self.assertTrue(run["find_calls"], "cmd_briefing must find the sandbox")
        called_no_create = any(
            kwargs.get("create_if_missing") is False or
            (len(args) > 0 and args[0] is False)
            for args, kwargs in run["find_calls"])
        self.assertTrue(called_no_create,
                        "find_or_create_daytona must be called with "
                        "create_if_missing=False: %r" % (run["find_calls"],))
        self.assertEqual(len(run["exec_calls"]), 3,
                         "cmd_briefing must make exactly 3 exec calls: %r"
                         % (run["exec_calls"],))
        labels = set()
        for call in run["exec_calls"]:
            self.assertEqual(call["timeout"], 60,
                             "exec_daytona timeout must be 60: %r" % (call,))
            for label in ("doctor", "healthz", "status"):
                if "%s --json" % label in call["cmd"]:
                    labels.add(label)
        self.assertEqual(labels, {"doctor", "healthz", "status"},
                         "exec commands must cover doctor/healthz/status --json: %r"
                         % (run["exec_calls"],))

    def test_cmd_briefing_json_degraded_ready_false_exit1(self):
        run = self._run_briefing(_doctor_fixture(), _healthz_fixture(ready=False),
                                 _status_fixture(), json_mode=True)
        self._assert_find_and_exec_calls(run)
        data = _parse_json_text(run["stdout"])
        self.assertIsNotNone(data, "stdout must be parseable JSON: %r" % run["stdout"][:500])
        self._assert_summary_shape(data, allow_r6_quota=True)
        self.assertEqual(data["verdict"], "degraded", "summary=%r" % (data,))
        self.assertIs(data["ready"], False, "summary=%r" % (data,))
        self.assertEqual(data["ctl_version"], "2.2.0", "summary=%r" % (data,))
        self.assertIsNotNone(run["exit_code"],
                             "cmd_briefing must sys.exit (returned %r instead)"
                             % (run["returned"],))
        self.assertEqual(run["exit_code"], 1,
                         "verdict degraded + ready False must exit 1: %r" % (run,))

    def test_cmd_briefing_json_ok_ready_true_exit0(self):
        doctor = _doctor_fixture()
        doctor["verdict"] = "ok"
        run = self._run_briefing(doctor, _healthz_fixture(ready=True),
                                 _status_fixture(), json_mode=True)
        self._assert_find_and_exec_calls(run)
        data = _parse_json_text(run["stdout"])
        self.assertIsNotNone(data, "stdout must be parseable JSON: %r" % run["stdout"][:500])
        self._assert_summary_shape(data, allow_r6_quota=True)
        self.assertEqual(data["verdict"], "ok", "summary=%r" % (data,))
        self.assertIs(data["ready"], True, "summary=%r" % (data,))
        self.assertIsNotNone(run["exit_code"],
                             "cmd_briefing must sys.exit (returned %r instead)"
                             % (run["returned"],))
        self.assertEqual(run["exit_code"], 0,
                         "verdict ok + ready True must exit 0: %r" % (run,))

    def test_cmd_briefing_missing_exit_code_no_mid_exit(self):
        doctor = _doctor_fixture()
        doctor["verdict"] = "ok"
        run = self._run_briefing(doctor, _healthz_fixture(ready=True),
                                 _status_fixture(), json_mode=True,
                                 missing_exit_for="doctor")
        self._assert_find_and_exec_calls(run)
        data = _parse_json_text(run["stdout"])
        self.assertIsNotNone(
            data, "missing exitCode must not abort before printing: %r" % run["stdout"][:500])
        self._assert_summary_shape(data, allow_r6_quota=True)
        self.assertTrue(data["errors"],
                        "missing exitCode must record an error: %r" % (data,))
        self.assertEqual(run["exit_code"], 0,
                         "ready True + non-critical verdict must exit 0: %r" % (run,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
