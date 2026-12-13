"""Offline Round-3 (EGM fix wave) tests: jarvis-ctl + jarvis-cloud + phone guards.

Contract: autonomy-plan.md Round 3 (A3/B3/C3). Fully offline.
Loader pattern (rounds 1-2): fresh mkdtemp JARVIS_HOME/XDG_CONFIG_HOME under
$HOME per class, env set BEFORE SourceFileLoader load, restored+rmtree in
tearDownClass; fake keyring files for auth-ready classes. jarvis-cloud is
loaded with JARVIS_VAULTED=1 set before load (bypasses ensure_vault re-exec).
Failures here may be missing-feature (A3/B3 not landed yet) vs logic -- the
assertion messages name the missing contract surface.
"""
import argparse
import contextlib
import importlib.machinery
import importlib.util
import inspect
import io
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
CLOUD_PATH = BASE / "bin" / "jarvis-cloud"
CONFIG_JSON_PATH = BASE / "daytona" / "config" / "jarvis-config.json"
_ORIG_HOME = Path.home()
GUARD_PATH = _ORIG_HOME / "jarvis-phone" / "jarvis-guard.sh"
RAM_GUARD_PATH = _ORIG_HOME / "jarvis-phone" / "ram-guard.py"

ENV_KEYS = (
    "JARVIS_HOME", "XDG_CONFIG_HOME", "JARVIS_COLAB_BIN", "JARVIS_VAULTED",
    "JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)
SECRET_ENV_KEYS = (
    "JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)


def _fresh_home(prefix=".jarvis-autonomy-r3-"):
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


def _find_wrap(mod):
    for name in ("wrap_script_with_checkpoint", "_wrap_script_with_checkpoint",
                 "wrap_script", "_wrap_script"):
        fn = getattr(mod, name, None)
        if callable(fn):
            return fn
    return None


def _find_safe_job_id(mod):
    for name in ("_safe_job_id", "safe_job_id", "_is_safe_job_id"):
        fn = getattr(mod, name, None)
        if callable(fn):
            return fn
    return None


class _CtlRound3TestCase(unittest.TestCase):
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
            cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r3")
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
                "jarvis-ctl missing %r (A3 contract not landed yet?)" % name)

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

    def _write_base_config(self):
        self._write_json_at(Path(self.ctl.CONFIG_PATH), {
            "retry_backoff_sec": [0, 0], "recovery_budget_per_hour": 5})


# ---------------- CTL pure helpers ----------------

class TestSafeJobIdRound3(_CtlRound3TestCase):
    def test_contract_surface_and_default_runtime_removed(self):
        self.assertNotIn("default_runtime", getattr(self.ctl, "DEFAULT_CONFIG", {}),
                         "A3#13: default_runtime must be removed from DEFAULT_CONFIG")
        self.assertEqual(self.ctl.DEFAULT_CONFIG.get("recovery_budget_per_hour"), 5)

    def test_safe_job_id_valid(self):
        fn = _find_safe_job_id(self.ctl)
        self.assertIsNotNone(fn, "_safe_job_id missing (A3#7 not landed yet?)")
        for jid in ("job-123", "job_abc.1", "A1", "a" * 128, "job-2026.12.12_x"):
            with self.subTest(jid=jid):
                self.assertTrue(bool(fn(jid)), "valid id rejected: %r" % jid)

    def test_safe_job_id_invalid_traversal_and_quotes(self):
        fn = _find_safe_job_id(self.ctl)
        self.assertIsNotNone(fn, "_safe_job_id missing (A3#7 not landed yet?)")
        bad = [
            "../etc/passwd", "a/../b", "..", "a..b", "job..1",
            "job'quote", 'job"quote', "job`tick", "job;rm", "job$(x)",
            "job with space", "", "-leading", ".leading", "job/name",
            "job\\name", "a" * 129,
        ]
        for jid in bad:
            with self.subTest(jid=jid):
                self.assertFalse(bool(fn(jid)), "unsafe id accepted: %r" % jid)


class TestWrapExtractRound3(_CtlRound3TestCase):
    def test_wrap_future_shebang_compiles(self):
        wrap = _find_wrap(self.ctl)
        self.require("wrap_script_with_checkpoint") if wrap is None else None
        self.assertIsNotNone(wrap, "wrap_script_with_checkpoint missing")
        samples = [
            "#!/usr/bin/env python3\n# coding: utf-8\n\n# comment\n"
            "from __future__ import annotations\n\nx: int = 1\nprint('hi')\n",
            "#!/usr/bin/env python3\nprint('plain')\n",
            "from __future__ import annotations\nprint('future')\n",
            "\n\n# only comments before future\nfrom __future__ import annotations\nprint(1)\n",
        ]
        for text in samples:
            with self.subTest(text=text[:40]):
                wrapped = wrap(text, "job-r3-wrap", {"step": 1})
                compile(wrapped, "<r3-wrap>", "exec")  # raises SyntaxError if header misplaced

    def test_wrap_load_checkpoint_default_semantics(self):
        # Regression (live smoke): empty prior ckpt must NOT seed {} over the
        # caller's default; non-empty prior must seed/overwrite.
        if Path("/content").is_dir():
            self.skipTest("/content exists on test host; ckpt dir resolution differs")
        wrap = _find_wrap(self.ctl)
        self.assertIsNotNone(wrap, "wrap_script_with_checkpoint missing")
        ckpt_dir = self.home / "ckpt-semantics"
        old = os.environ.get("JARVIS_CKPT_DIR")
        os.environ["JARVIS_CKPT_DIR"] = str(ckpt_dir)
        try:
            ns = {}
            exec(wrap("result = jarvis_load_checkpoint({'steps': []})\n"
                      "result.setdefault('steps', []).append('x')\n", "job-r3-load-default", {}), ns)
            self.assertEqual(ns["result"], {"steps": ["x"]})
            ns2 = {}
            exec(wrap("result = jarvis_load_checkpoint({'steps': []})\n", "job-r3-load-seeded", {"steps": ["seed"]}), ns2)
            self.assertEqual(ns2["result"], {"steps": ["seed"]})
        finally:
            if old is None:
                os.environ.pop("JARVIS_CKPT_DIR", None)
            else:
                os.environ["JARVIS_CKPT_DIR"] = old

    def test_extract_checkpoints_dict_only(self):
        self.require("extract_checkpoints")
        ckpt, clean = self.ctl.extract_checkpoints(
            'JARVIS_CKPT_JSON:"just-a-string"\nhello\nJARVIS_CKPT_JSON:{"step": 2}\nworld\n',
            {"fallback": True})
        self.assertIsInstance(ckpt, dict)
        self.assertEqual(ckpt, {"step": 2})
        self.assertNotIn("JARVIS_CKPT_JSON", clean)
        self.assertIn("hello", clean)
        ckpt2, clean2 = self.ctl.extract_checkpoints(
            'JARVIS_CKPT_JSON:"nope"\nonly\n', {"a": 1})
        self.assertIsInstance(ckpt2, dict, "string checkpoint must be ignored (dict-only)")
        self.assertEqual(ckpt2, {"a": 1})
        self.assertEqual(clean2, "only")


# ---------------- CTL stop / watchdog ----------------

class TestStopCancelsRound3(_CtlRound3TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("stop_colab_session", "run_colab")
        self._write_base_config()
        self._clear_jobs()
        self._seed_snapshot(expected_active=True)
        self._seed_job("job-r3-run", status="running", checkpoint={"s": 1})
        self._seed_job("job-r3-pre", status="preflight")
        self._seed_job("job-r3-done", status="completed")

    @staticmethod
    def _cancelled_ids(result):
        ids = []
        for item in result.get("cancelled_jobs") or []:
            ids.append(item.get("job_id") if isinstance(item, dict) else str(item))
        return ids

    def test_stop_rc0_cancels_running_not_preflight(self):
        # Round-4 contract change (EGM F03): manual stop now cancels
        # running+queued+preflight (cooperative cancellation); the
        # runtime-mismatch internal stop passes cancel_preflight=False so a
        # dispatch never cancels its own preflight job during ensure.
        with mock.patch.object(self.ctl, "run_colab", return_value=(0, "", "")):
            result = self.ctl.stop_colab_session("jarvis-colab", reason="test_stop")
        self.assertIsInstance(result, dict)
        self.assertEqual(self._read_job("job-r3-run").get("status"), "cancelled",
                         "running job must be cancelled on stop")
        self.assertEqual(self._read_job("job-r3-pre").get("status"), "cancelled",
                         "preflight job must be cancelled on manual stop (round-4 contract)")
        self.assertEqual(self._read_job("job-r3-done").get("status"), "completed")
        cancelled = self._cancelled_ids(result)
        self.assertIn("job-r3-run", cancelled, "result=%r" % result)
        self.assertIn("job-r3-pre", cancelled, "result=%r" % result)
        self.assertIs(self._read_snapshot().get("expected_active"), False)

    def test_stop_rc_nonzero_expected_active_stays_true(self):
        with mock.patch.object(self.ctl, "run_colab", return_value=(1, "", "boom")):
            result = self.ctl.stop_colab_session("jarvis-colab", reason="test_stop")
        self.assertIs(self._read_snapshot().get("expected_active"), True,
                      "failed stop must keep expected_active=True: %r" % result)


class TestWatchdogRound3(_CtlRound3TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("watchdog_tick", "run_colab", "recover_colab", "dispatch_job")
        self._write_base_config()
        self._clear_jobs()

    def test_recovery_budget_exhausted(self):
        now = int(time.time())
        self._seed_snapshot(expected_active=True,
                            recovery_epochs=[now - 10 * i for i in range(5)])
        self._seed_job("job-r3-budget", status="running", checkpoint={"s": 1})
        with mock.patch.object(self.ctl, "run_colab", return_value=(0, "", "")), \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True}) as m_rec, \
                mock.patch.object(self.ctl, "dispatch_job",
                                  return_value={"ok": True}) as m_disp:
            result = self.ctl.watchdog_tick()
        m_rec.assert_not_called()
        m_disp.assert_not_called()
        snap = self._read_snapshot()
        self.assertEqual(snap.get("last_status"), "recovery_exhausted",
                         "snapshot=%r result=%r" % (snap, result))

    def test_async_resume_thread(self):
        self._seed_snapshot(expected_active=True, recovery_epochs=[])
        self._seed_job("job-r3-async", status="running", checkpoint={"step": 3})
        event = threading.Event()
        seen = {}

        def fake_dispatch(*args, **kwargs):
            seen["thread"] = threading.current_thread().name
            seen["args"] = args
            seen["kwargs"] = kwargs
            time.sleep(0.3)
            event.set()
            return {"ok": True}

        with mock.patch.object(self.ctl, "run_colab", return_value=(0, "", "")), \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True, "snapshot": {}, "session": {}}) as m_rec, \
                mock.patch.object(self.ctl, "dispatch_job", side_effect=fake_dispatch):
            result = self.ctl.watchdog_tick()
        self.assertIsInstance(result, dict)
        actions = result.get("actions") or []
        self.assertTrue(any(str(a).startswith("resumed_job_async") for a in actions),
                        "expected resumed_job_async action, got %r" % (actions,))
        self.assertTrue(m_rec.called)
        deadline = time.time() + 3
        while time.time() < deadline and not event.wait(0.1):
            pass
        self.assertTrue(event.is_set(), "async dispatch thread never ran dispatch_job")
        self.assertNotEqual(seen.get("thread"), "MainThread",
                            "resume must run off the watchdog thread: %r" % seen)

    def test_checkpointless_running_fails_session_lost(self):
        self._seed_snapshot(expected_active=True, recovery_epochs=[])
        # Age the job past the 120s session-lost grace (R8): a just-started
        # checkpointless job is deferred one tick (ensure-in-flight race);
        # an hour-old running job with a missing session terminal-fails.
        _old = int(time.time()) - 3600
        self._seed_job("job-r3-nockpt", status="running", checkpoint={},
                       started_epoch=_old, created_epoch=_old,
                       created_at=_iso(_old), updated_at=_iso(_old),
                       updated_epoch=_old)
        with mock.patch.object(self.ctl, "run_colab", return_value=(0, "", "")), \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True, "snapshot": {}, "session": {}}), \
                mock.patch.object(self.ctl, "dispatch_job",
                                  return_value={"ok": True}) as m_disp:
            self.ctl.watchdog_tick()
        m_disp.assert_not_called()
        job = self._read_job("job-r3-nockpt")
        self.assertEqual(job.get("status"), "failed", "job=%r" % job)
        self.assertIn("session_lost_no_checkpoint", str(job.get("error") or ""),
                      "job=%r" % job)
        self.assertEqual(job.get("failure_class"), "session_lost", "job=%r" % job)


class TestCompilePreflightRound3(_CtlRound3TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("dispatch_job", "ensure_colab_session", "run_colab")
        self._write_base_config()
        self._clear_jobs()
        self.script_path = self.home / "syntax_bad.py"
        self.script_path.write_text("def broken(:\n    print(1)\n", encoding="utf-8")

    def test_syntax_error_preflight_ensure_not_called(self):
        with mock.patch.object(self.ctl, "ensure_colab_session",
                               return_value={"ok": True}) as m_ensure, \
                mock.patch.object(self.ctl, "run_colab",
                                  return_value=(0, "", "")) as m_run, \
                mock.patch.object(self.ctl, "recover_colab",
                                  return_value={"ok": True}) as m_rec:
            result = self.ctl.dispatch_job(str(self.script_path),
                                           job_id="job-r3-syntax")
        self.assertIs(result.get("ok"), False, "result=%r" % result)
        m_ensure.assert_not_called()
        m_run.assert_not_called()
        m_rec.assert_not_called()
        job = self._read_job("job-r3-syntax")
        self.assertEqual(job.get("failure_class"), "fatal", "job=%r" % job)
        self.assertEqual(job.get("status"), "failed", "job=%r" % job)


class TestPyRound3(_CtlRound3TestCase):
    AUTH_READY = True

    def setUp(self):
        self.require("run_colab", "ensure_colab_session")
        self._write_base_config()

    def test_py_inprocess_temp_content_and_rc(self):
        CODE = "print('PY_R3')\nvalue = 41 + 1\n"
        captured = {}

        def fake_run(args, timeout=None, **kw):
            captured["args"] = list(args)
            captured["timeout"] = timeout
            if "-f" in args:
                captured["content"] = Path(args[args.index("-f") + 1]).read_text(encoding="utf-8")
            return (7, "py-out-r3", "py-err-r3")

        fn = None
        for name in ("cmd_py", "py_cmd", "run_py", "cmd_run_py", "execute_py", "run_code"):
            if callable(getattr(self.ctl, name, None)):
                fn = getattr(self.ctl, name)
                break
        out_buf = io.StringIO()
        result = None
        exit_code = None
        with mock.patch.object(self.ctl, "ensure_colab_session",
                               return_value={"ok": True, "snapshot": {}}) as m_ensure, \
                mock.patch.object(self.ctl, "run_colab", side_effect=fake_run):
            try:
                with contextlib.redirect_stdout(out_buf):
                    if fn is not None:
                        try:
                            params = list(inspect.signature(fn).parameters)
                        except Exception:
                            params = []
                        if params and params[0] in ("args", "namespace", "a"):
                            ns = argparse.Namespace(code=CODE, timeout=300,
                                                    script=CODE, text=CODE)
                            result = fn(ns)
                        elif len(params) >= 2:
                            result = fn(CODE, 300)
                        else:
                            result = fn(CODE)
                    else:
                        with mock.patch.object(sys, "argv",
                                                ["jarvis-ctl", "py", "--code", CODE]):
                            try:
                                self.ctl.main()
                            except SystemExit as exc:
                                exit_code = exc.code
            except SystemExit as exc:
                exit_code = exc.code
        self.assertTrue(m_ensure.called, "py must ensure a cpu session first")
        self.assertEqual(captured.get("content"), CODE,
                         "py temp file must contain raw code (no wrap): %r args=%r"
                         % (captured.get("content"), captured.get("args")))
        rc = None
        if isinstance(result, dict):
            rc = result.get("rc", result.get("returncode"))
            if rc is None and result.get("ok") is False:
                rc = exit_code
        elif isinstance(result, int):
            rc = result
        if rc is None and exit_code is not None:
            rc = exit_code
        if rc is None:
            try:
                parsed = json.loads(out_buf.getvalue())
                rc = parsed.get("rc", parsed.get("returncode"))
            except Exception:
                rc = None
        self.assertEqual(rc, 7,
                         "py rc passthrough: rc=%r result=%r exit=%r stdout=%r (entry fn=%r missing-feature?)"
                         % (rc, result, exit_code, out_buf.getvalue()[:300],
                            getattr(fn, "__name__", None)))


# ---------------- CTL subprocess CLI ----------------

class _CtlCliRound3(_CtlRound3TestCase):
    def _cli_env(self):
        env = dict(os.environ)
        env["JARVIS_HOME"] = str(self.home)
        env["XDG_CONFIG_HOME"] = str(self.home)
        env["JARVIS_COLAB_BIN"] = "/bin/false"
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
        self.fail("no JSON in stdout=%r stderr=%r" % (proc.stdout[:500], proc.stderr[:500]))


class TestJobsCliRound3(_CtlCliRound3):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._seed_job("job-r3-cli", status="running", checkpoint={"s": 1})
        cls._seed_job("job-r3-cli-done", status="completed")
        log = Path(cls.ctl.LOGS_DIR) / "job-r3-cli.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("line-one\nline-two\nline-three\n", encoding="utf-8")

    def test_jobs_list(self):
        proc = self._run_cli("jobs", "list", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._parse_json(proc)
        ids = [j.get("job_id") if isinstance(j, dict) else str(j)
               for j in data.get("jobs") or []]
        self.assertIn("job-r3-cli", ids, "data=%r" % data)
        self.assertEqual(data.get("count"), len(data.get("jobs") or []))

    def test_jobs_list_status_filter(self):
        proc = self._run_cli("jobs", "list", "--status", "completed", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._parse_json(proc)
        for job in data.get("jobs") or []:
            self.assertEqual(job.get("status"), "completed")

    def test_jobs_show(self):
        proc = self._run_cli("jobs", "show", "job-r3-cli")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._parse_json(proc)
        job = data.get("job") if isinstance(data.get("job"), dict) else data
        self.assertEqual(job.get("job_id"), "job-r3-cli", "data=%r" % data)

    def test_jobs_show_missing_exit1(self):
        proc = self._run_cli("jobs", "show", "job-r3-missing")
        self.assertEqual(proc.returncode, 1,
                         "missing job must exit 1: rc=%r out=%r" % (proc.returncode, proc.stdout))

    def test_jobs_log(self):
        proc = self._run_cli("jobs", "log", "job-r3-cli")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._parse_json(proc)
        self.assertEqual(data.get("job_id"), "job-r3-cli", "data=%r" % data)
        lines = data.get("lines") or []
        self.assertIn("line-one", lines)
        self.assertIn("line-three", lines)
        self.assertIn("job-r3-cli", str(data.get("log_path") or ""))


class TestCtlVersionRound3(_CtlCliRound3):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _make_auth_ready(cls.home)

    def test_ctl_version_constant(self):
        self.require("CTL_VERSION")
        self.assertEqual(self.ctl.CTL_VERSION, "2.3.0")

    def test_healthz_ctl_version_subprocess(self):
        proc = self._run_cli("healthz", "--json")
        data = self._parse_json(proc)
        self.assertEqual(data.get("ctl_version"), "2.3.0",
                         "healthz payload missing ctl_version: %r" % data)

    def test_status_ctl_version_subprocess(self):
        proc = self._run_cli("status", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = self._parse_json(proc)
        self.assertEqual(data.get("ctl_version"), "2.3.0",
                         "status payload missing ctl_version: %r" % data)


class TestConfigValidationRound3(_CtlRound3TestCase):
    def _load_with(self, cfg):
        self._write_json_at(Path(self.ctl.CONFIG_PATH), cfg)
        return self.ctl.load_config()

    def test_repo_config_json_keys(self):
        cfg = json.loads(CONFIG_JSON_PATH.read_text(encoding="utf-8"))
        self.assertNotIn("default_runtime", cfg, "C3 config: remove default_runtime")
        self.assertEqual(cfg.get("recovery_budget_per_hour"), 5)

    def test_bad_values_coerced_with_errors(self):
        self.require("load_config", "DEFAULT_CONFIG")
        cfg = self._load_with({
            "heartbeat_stale_sec": "bad-int",
            "fallback_chain": "not-a-dict",
            "recovery_budget_per_hour": 5,
        })
        errors = cfg.get("_config_errors")
        self.assertTrue(errors, "bad config must record _config_errors: %r" % cfg)
        self.assertEqual(cfg.get("heartbeat_stale_sec"),
                         self.ctl.DEFAULT_CONFIG["heartbeat_stale_sec"])
        self.assertEqual(cfg.get("fallback_chain"),
                         self.ctl.DEFAULT_CONFIG["fallback_chain"])

    def test_bad_fallback_empty_list(self):
        cfg = self._load_with({"fallback_chain": {"cpu": []}})
        self.assertTrue(cfg.get("_config_errors"),
                        "empty fallback list must error: %r" % cfg)
        self.assertEqual(cfg.get("fallback_chain"),
                         self.ctl.DEFAULT_CONFIG["fallback_chain"])

    def test_valid_config_no_errors(self):
        cfg = self._load_with({
            "heartbeat_stale_sec": 120,
            "fallback_chain": {"cpu": ["cpu"], "t4": ["t4", "cpu"]},
            "recovery_budget_per_hour": 5,
            "never_auto_stop_daytona": True,
        })
        self.assertFalse(cfg.get("_config_errors"),
                         "valid config must have no errors: %r" % cfg.get("_config_errors"))
        self.assertEqual(cfg.get("heartbeat_stale_sec"), 120)


# ---------------- CLOUD (module load) ----------------

class TestCloudRound3(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home(".jarvis-cloud-r3-")
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ["JARVIS_VAULTED"] = "1"  # before load: bypass ensure_vault re-exec
        for key in SECRET_ENV_KEYS:
            os.environ.pop(key, None)
        try:
            cls.cloud = _load_module(CLOUD_PATH, "jarvis_cloud_r3")
            cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r3_cloud")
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

    def require_cloud(self, *names):
        for name in names:
            self.assertTrue(hasattr(self.cloud, name),
                            "jarvis-cloud missing %r (B3 contract not landed yet?)" % name)

    @staticmethod
    def _unnamed_cpu():
        return {"name": "?", "endpoint": "ep-foreign-1", "hardware": "CPU",
                "shape": "standard", "variant": "base", "status": "RUNNING"}

    @staticmethod
    def _sessions_text(sessions):
        lines = []
        for s in sessions:
            lines.append("[%s] %s | Hardware: %s | Shape: %s | Variant: %s | Status: %s"
                         % (s.get("name"), s.get("endpoint"), s.get("hardware"),
                            s.get("shape", "standard"), s.get("variant", "base"),
                            s.get("status", "RUNNING")))
        return "\n".join(lines) + ("\n" if lines else "")

    def _fake_run(self, sessions, calls, new_rc=0, stop_rc=0):
        def fake(args, timeout=90, **kw):
            calls.append(list(args))
            if not args:
                return (0, "", "")
            if args[0] == "sessions":
                return (0, self._sessions_text(sessions), "")
            if args[0] == "new":
                return (new_rc, "NEW_OK" if new_rc == 0 else "", "new-err" if new_rc else "")
            if args[0] == "stop":
                return (stop_rc, "", "stop-err" if stop_rc else "")
            if args[0] == "status":
                return (0, self._sessions_text(sessions), "")
            return (0, "", "")
        return fake

    def _patch_sessions(self, sessions, calls, **kw):
        return (
            mock.patch.object(self.cloud, "_phone_colab_sessions",
                              return_value=(list(sessions), {"rc": 0, "out": "", "err": ""})),
            mock.patch.object(self.cloud, "_phone_colab_run",
                              side_effect=self._fake_run(sessions, calls, **kw)),
        )

    @staticmethod
    def _stop_idents(calls):
        idents = []
        for call in calls:
            if call and call[0] == "stop":
                if "-s" in call:
                    idents.append(call[call.index("-s") + 1])
                elif len(call) > 1:
                    idents.append(call[1])
        return idents

    def test_ensure_unnamed_ident_is_endpoint(self):
        self.require_cloud("_ensure_phone_session", "_phone_colab_run")
        sessions = [self._unnamed_cpu()]
        calls = []
        p_sess, p_run = self._patch_sessions(sessions, calls)
        with p_sess, p_run:
            ident, info = self.cloud._ensure_phone_session("cpu")
        self.assertEqual(ident, "ep-foreign-1",
                         "unnamed session ident must be endpoint: ident=%r info=%r" % (ident, info))
        self.assertIs(info.get("foreign_existing"), True, "info=%r" % info)
        self.assertFalse(info.get("created"), "info=%r" % info)
        self.assertFalse(any(c and c[0] == "new" for c in calls), "calls=%r" % calls)

    def test_ensure_gpu_mismatch_unnamed_cpu_creates(self):
        self.require_cloud("_ensure_phone_session", "_phone_colab_run")
        sessions = [self._unnamed_cpu()]
        calls = []
        p_sess, p_run = self._patch_sessions(sessions, calls, new_rc=0)
        with p_sess, p_run:
            ident, info = self.cloud._ensure_phone_session("t4")
        self.assertEqual(ident, "jarvis-colab", "info=%r" % info)
        self.assertIs(info.get("created"), True, "info=%r" % info)
        self.assertTrue(any(c and c[0] == "new" for c in calls),
                        "gpu mismatch must create new session: calls=%r" % calls)

    def test_phone_stop_target_only(self):
        self.require_cloud("_phone_stop_session", "_phone_colab_run")
        sessions = [
            {"name": "jarvis-colab", "endpoint": "ep-target", "hardware": "CPU",
             "shape": "standard", "variant": "base", "status": "RUNNING"},
            {"name": "other-name", "endpoint": "ep-other", "hardware": "CPU",
             "shape": "standard", "variant": "base", "status": "RUNNING"},
        ]
        calls = []
        p_sess, p_run = self._patch_sessions(sessions, calls, stop_rc=1)
        with p_sess, p_run:
            result = self.cloud._phone_stop_session("ep-target")
        self.assertIs(result.get("ok"), False, "result=%r" % result)
        self.assertEqual(self._stop_idents(calls), ["ep-target"],
                         "stop must attempt ONLY target ident: calls=%r result=%r"
                         % (calls, result))

    def test_relay_may_stop_table(self):
        self.require_cloud("_relay_may_stop")
        cases = [
            (("jarvis-colab", {"created": True}), True),
            (("ep-foreign-1", {"created": True}), True),
            (("jarvis-colab", {"created": False, "reused_named": True}), False),
            (("jarvis-colab", {"reused_named": True}), False),
            (("ep-foreign-1", {"created": False, "foreign_existing": True}), False),
            (("ep-foreign-1", {"foreign_existing": True}), False),
        ]
        for (session, info), expected in cases:
            with self.subTest(session=session, info=info):
                self.assertIs(bool(self.cloud._relay_may_stop(session, info)), expected)

    def test_sync_classify_failure(self):
        self.require_cloud("classify_failure")
        self.assertTrue(hasattr(self.ctl, "classify_failure"))
        samples = [
            (1, "SyntaxError: invalid syntax", ""),
            (1, "", "ModuleNotFoundError: No module named 'x'"),
            (1, "", "401 Unauthorized"),
            (1, "", "connection reset by peer"),
            (1, 'JARVIS_CKPT_JSON:{"step": 1}', "Simulated Colab session termination mid-job"),
            (0, "ok", ""),
            (124, "", "timed out"),
        ]
        for rc, out, err in samples:
            with self.subTest(rc=rc, out=out[:30], err=err[:30]):
                self.assertEqual(self.cloud.classify_failure(rc, out, err),
                                 self.ctl.classify_failure(rc, out, err),
                                 "classify_failure out of sync ctl/cloud")

    def test_sync_wrap_output(self):
        ctl_wrap = _find_wrap(self.ctl)
        cloud_wrap = _find_wrap(self.cloud)
        self.assertIsNotNone(ctl_wrap, "ctl wrap fn missing (A3?)")
        self.assertIsNotNone(cloud_wrap, "cloud wrap fn missing (B3?)")
        script = ("#!/usr/bin/env python3\nfrom __future__ import annotations\n"
                  "print('sync-r3')\n")
        for text in (script, "print('plain')\n"):
            with self.subTest(text=text[:30]):
                self.assertEqual(cloud_wrap(text, "job-r3-sync", {"s": 1}),
                                 ctl_wrap(text, "job-r3-sync", {"s": 1}),
                                 "wrap output out of sync ctl/cloud")


# ---------------- Phone guards ----------------

class TestJarvisGuardRound3(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = _fresh_home(".jarvis-guard-r3-")
        cls.bash = shutil.which("bash")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)

    def _run_guard(self, scenario):
        self.assertTrue(GUARD_PATH.is_file(), "guard script missing at %s (B3#13?)" % GUARD_PATH)
        self.assertIsNotNone(self.bash, "bash not found via shutil.which")
        tag = scenario.replace("-", "_")
        test_home = self.home / tag
        fake_home = test_home / "home"
        state_dir = test_home / "state"
        (fake_home / "jarvis-phone").mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)
        fake = test_home / "jarvis-cloud"
        fake.write_text(
            "#!%s\n" % self.bash
            + 'STATE_DIR="${FAKE_STATE_DIR:?}"\n'
            + 'mkdir -p "$STATE_DIR"\n'
            + 'scenario="${FAKE_SCENARIO:-healthy}"\n'
            + 'case "${1:-}" in\n'
            + '  heartbeat) exit 0 ;;\n'
            + '  keepalive) echo "fake keepalive" >> "$STATE_DIR/calls.log"; exit 0 ;;\n'
            + '  exec)\n'
            + '    shift; joined="$*"\n'
            + '    echo "exec $joined" >> "$STATE_DIR/calls.log"\n'
            + '    case "$joined" in\n'
            + '      *"--daemon"*)\n'
            + '        touch "$STATE_DIR/restarted"; echo "WD_STARTED"; exit 0 ;;\n'
            + '    esac\n'
            + '    case "$joined" in\n'
            + '      *RUNNING*|*kill*|*pgrep*|*watchdog.pid*)\n'
            + '        if [ "$scenario" = "healthy" ]; then echo RUNNING;\n'
            + '        elif [ "$scenario" = "dead-daemon" ] && [ -f "$STATE_DIR/restarted" ]; then echo RUNNING;\n'
            + '        else echo NOTRUNNING; fi; exit 0 ;;\n'
            + '    esac\n'
            + '    echo ""; exit 0 ;;\n'
            + '  *) echo "fake-unknown $*" >> "$STATE_DIR/calls.log"; exit 0 ;;\n'
            + 'esac\n',
            encoding="utf-8")
        fake.chmod(0o755)
        env = dict(os.environ)
        env["HOME"] = str(fake_home)
        env["JARVIS_CLOUD_BIN"] = str(fake)
        env["FAKE_SCENARIO"] = scenario
        env["FAKE_STATE_DIR"] = str(state_dir)
        env["GUARD_SETTLE_SEC"] = "0"
        env["GUARD_POLL_SEC"] = "1"
        env["GUARD_POLLS"] = "3"
        proc = subprocess.run([self.bash, str(GUARD_PATH)], env=env,
                              capture_output=True, text=True, timeout=90,
                              cwd=str(test_home))
        log_path = fake_home / "jarvis-phone" / "jarvis-guard.log"
        log_text = log_path.read_text(encoding="utf-8") if log_path.is_file() else ""
        return proc, log_text + "\n" + (proc.stdout or "") + "\n" + (proc.stderr or "")

    def test_guard_healthy_exit0(self):
        proc, _ = self._run_guard("healthy")
        self.assertEqual(proc.returncode, 0,
                         "healthy guard must exit 0: out=%r err=%r" % (proc.stdout, proc.stderr))

    def test_guard_dead_daemon_restart_exit0(self):
        proc, combined = self._run_guard("dead-daemon")
        self.assertEqual(proc.returncode, 0,
                         "dead-daemon guard must heal+exit 0: %r" % combined[-2000:])
        self.assertIn("restart", combined.lower(),
                      "guard log must show restart: %r" % combined[-2000:])

    def test_guard_still_dead_exit1(self):
        proc, _ = self._run_guard("still-dead")
        self.assertEqual(proc.returncode, 1,
                         "still-dead guard must exit 1: out=%r err=%r" % (proc.stdout, proc.stderr))


class TestRamGuardRound3(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_home_env = os.environ.get("HOME")
        cls.home = _fresh_home(".jarvis-ramguard-r3-")
        os.environ["HOME"] = str(cls.home)
        (cls.home / "jarvis-phone").mkdir(parents=True, exist_ok=True)
        try:
            cls.ram = _load_module(RAM_GUARD_PATH, "ram_guard_r3")
        except Exception:
            shutil.rmtree(cls.home, ignore_errors=True)
            if cls._saved_home_env is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = cls._saved_home_env
            raise
        # Point any lease constants at the tmp home lease file.
        lease = cls.home / "jarvis-phone" / "relay-lease.json"
        for attr in ("LEASE_PATH", "RELAY_LEASE_PATH", "LEASE_FILE", "RELAY_LEASE_FILE"):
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

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "_saved_home_env", None) is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = cls._saved_home_env
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)

    def _lease_candidates(self):
        paths = {self.home / "jarvis-phone" / "relay-lease.json"}
        for attr in ("LEASE_PATH", "RELAY_LEASE_PATH", "LEASE_FILE", "RELAY_LEASE_FILE"):
            value = getattr(self.ram, attr, None)
            if value:
                paths.add(Path(value))
        mod_home = getattr(self.ram, "HOME", None)
        if mod_home:
            paths.add(Path(mod_home) / "jarvis-phone" / "relay-lease.json")
        return paths

    def _write_lease(self):
        data = {"pid": os.getpid(), "job_id": "job-r3-lease",
                "session": "jarvis-colab", "epoch": int(time.time())}
        for path in self._lease_candidates():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")

    @staticmethod
    def _fake_su_whitelist(cmd, timeout=60, **kw):
        if "deviceidle whitelist" in cmd:
            return (0, "system-excidle,com.example.app,10054\n", "")
        return (0, "", "")

    def test_extra_protected_whitelist_pkg(self):
        self.assertTrue(RAM_GUARD_PATH.is_file(), "ram-guard.py missing at %s" % RAM_GUARD_PATH)
        self.assertTrue(callable(getattr(self.ram, "extra_protected", None)),
                        "ram-guard extra_protected missing (B3#12?)")
        with mock.patch.object(self.ram, "su", side_effect=self._fake_su_whitelist):
            protected = self.ram.extra_protected()
        self.assertIn("com.example.app", protected,
                      "whitelist 'type,pkg,uid' pkg not parsed: %r" % (protected,))

    def _dry_main_termux_skipped(self):
        self._write_lease()
        stopped_cmds = []

        def fake_su(cmd, timeout=60, **kw):
            if "deviceidle whitelist" in cmd:
                return (0, "system-excidle,com.example.app,10054\n", "")
            if "dumpsys meminfo" in cmd:
                return (0, "Total PSS by process:\n"
                        "  900,000K: com.termux (pid 424242)\n"
                        "  800,000K: com.example.app (pid 424243)\n"
                        "  700,000K: com.other.app (pid 424244)\n"
                        "\nTotal PSS by OOM adjustment:\n", "")
            if "force-stop" in cmd:
                stopped_cmds.append(cmd)
                return (0, "", "")
            return (0, "", "")

        log_path = getattr(self.ram, "LOG", None)
        if log_path:
            try:
                Path(log_path).parent.mkdir(parents=True, exist_ok=True)
                if Path(log_path).is_file():
                    Path(log_path).unlink()
            except Exception:
                pass
        buf = io.StringIO()
        rc = None
        patches = [
            mock.patch.object(self.ram, "su", side_effect=fake_su),
            mock.patch.object(sys, "argv", ["ram-guard.py", "--dry-run"]),
        ]
        if hasattr(self.ram, "oom_adj"):
            patches.append(mock.patch.object(self.ram, "oom_adj", return_value=900))
        if hasattr(self.ram, "mem_available_mb"):
            patches.append(mock.patch.object(self.ram, "mem_available_mb", return_value=9999))
        for p in patches:
            p.start()
        try:
            with contextlib.redirect_stdout(buf):
                rc = self.ram.main()
        finally:
            for p in patches:
                p.stop()
        output = buf.getvalue()
        if log_path and Path(log_path).is_file():
            output += "\n" + Path(log_path).read_text(encoding="utf-8", errors="replace")
        termux_would = any("com.termux" in line and ("would" in line)
                           for line in output.splitlines())
        other_would = (("com.other.app" in output)
                       and (("would-stop" in output) or ("would_stop" in output)
                            or ("DRY-RUN" in output)))
        passed = (rc == 0 and other_would and not termux_would
                  and not any("com.termux" in c for c in stopped_cmds))
        return passed, "rc=%r other_would=%r termux_would=%r stopped=%r output=%r" % (
            rc, other_would, termux_would, stopped_cmds, output[-2000:])

    def test_lease_active_protects_termux(self):
        self.assertTrue(RAM_GUARD_PATH.is_file(), "ram-guard.py missing at %s" % RAM_GUARD_PATH)
        self._write_lease()
        attempts = []
        for name in ("extra_protected", "protected_packages", "build_protected",
                     "_protected_packages", "protected_set", "collect_protected"):
            fn = getattr(self.ram, name, None)
            if not callable(fn):
                continue
            try:
                with mock.patch.object(self.ram, "su", side_effect=self._fake_su_whitelist):
                    result = fn()
            except Exception as exc:
                attempts.append("%s raised %r" % (name, exc))
                continue
            attempts.append("%s -> %r" % (name, result))
            try:
                if result and "com.termux" in result:
                    return
            except Exception:
                pass
        helper_ok = False
        for name in ("relay_lease_active", "lease_active", "_relay_lease_active",
                     "is_relay_lease_active", "relay_lease_protected"):
            fn = getattr(self.ram, name, None)
            if callable(fn):
                try:
                    helper_ok = helper_ok or (fn() is True)
                except Exception:
                    pass
        passed, detail = self._dry_main_termux_skipped()
        if passed or helper_ok:
            return
        self.fail("lease-active com.termux not protected via builder/helper/dry-main. "
                  "attempts=%r dry=%s" % (attempts, detail))


if __name__ == "__main__":
    unittest.main(verbosity=2)
