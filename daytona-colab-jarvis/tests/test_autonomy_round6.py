"""Offline Round-6 (EGM round-4 fix wave) tests: jarvis-ctl prune + jarvis-cloud version/artex/briefing quota.

Contract: A6 (jarvis-ctl select_prunable_jobs / prune_jobs / `prune` CLI)
and B6 (jarvis-cloud compare_versions / local_ctl_version / cmd_version /
probe_artex / cmd_artex / cmd_prune / cmd_briefing quota attach). Fully
offline: urlopen is mocked (loopback strings only as env/default values,
never actually reached), Daytona exec/find are mocked, and ctl subprocess
runs use sys.executable on the ctl file with a fresh JARVIS_HOME.

Isolation pattern copied from rounds 3-5: fresh mkdtemp JARVIS_HOME /
XDG_CONFIG_HOME under $HOME per class, env set BEFORE SourceFileLoader
load, restored + rmtree in tearDownClass; jarvis-cloud loaded with
JARVIS_VAULTED=1 before load (bypasses ensure_vault re-exec).
A6/B6 implement in parallel against the same contract, so a failure here
may be missing-feature (contract surface not landed yet) vs logic --
assertion messages name the missing contract item.

Import note for probe_artex: jarvis-cloud currently does a module-level
`import urllib.request` and calls `urllib.request.urlopen`, so tests
patch `urllib.request.urlopen` globally; the patch helper also patches a
cloud-level `urlopen` attribute if B6 imports it by name, so either
import style is covered.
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
import time
import types
import unittest
import urllib.error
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
    "GOOGLE_APPLICATION_CREDENTIALS", "ARTEX_BASE_URL",
)
SECRET_ENV_KEYS = (
    "JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)

DAY = 86400
MAX_AGE = 30 * DAY
NOW_FIXED = 1700000000


def _fresh_home(prefix=".jarvis-autonomy-r6-"):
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


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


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


# ---------------- CTL base ----------------

class _CtlRound6TestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home()
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ.pop("JARVIS_VAULTED", None)
        os.environ.pop("ARTEX_BASE_URL", None)
        for key in SECRET_ENV_KEYS:
            os.environ.pop(key, None)
        try:
            cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r6")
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
                "jarvis-ctl missing %r (A6 contract not landed yet?)" % name)

    @classmethod
    def _write_json_at(cls, path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    @classmethod
    def _seed_job_file(cls, jid, status="completed", epoch=None, with_log=True):
        if epoch is None:
            epoch = int(time.time()) - 40 * DAY
        job = {
            "job_id": jid, "script": "/nonexistent/%s.py" % jid,
            "workload": "cpu", "runtime_reason": "test", "status": status,
            "attempt": 1, "max_attempts": 3, "checkpoint": {},
            "log_path": str(Path(cls.ctl.LOGS_DIR) / ("%s.log" % jid)),
            "created_at": _iso(epoch), "created_epoch": epoch,
            "updated_at": _iso(epoch), "updated_epoch": epoch,
            "finished_at": _iso(epoch), "finished_epoch": epoch,
        }
        cls._write_json_at(Path(cls.ctl.JOBS_DIR) / ("%s.json" % jid), job)
        if with_log:
            log = Path(cls.ctl.LOGS_DIR) / ("%s.log" % jid)
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text("log-line-for-%s\n" % jid, encoding="utf-8")
        return job

    def _clear_jobs_and_logs(self):
        jobs_dir = Path(self.ctl.JOBS_DIR)
        if jobs_dir.is_dir():
            for p in jobs_dir.glob("*.json"):
                p.unlink()
        logs_dir = Path(self.ctl.LOGS_DIR)
        if logs_dir.is_dir():
            for p in logs_dir.glob("*.log"):
                p.unlink()

    def _cli_env(self):
        env = dict(os.environ)
        env["JARVIS_HOME"] = str(self.home)
        env["XDG_CONFIG_HOME"] = str(self.home)
        env["JARVIS_COLAB_BIN"] = "/bin/false"
        env.pop("JARVIS_VAULTED", None)
        env.pop("ARTEX_BASE_URL", None)
        for key in SECRET_ENV_KEYS:
            env.pop(key, None)
        return env

    def _run_cli(self, *args):
        return subprocess.run([sys.executable, str(CTL_PATH), *args],
                              env=self._cli_env(), capture_output=True,
                              text=True, timeout=60)

    def _parse_json(self, proc):
        for stream in (proc.stdout, proc.stderr):
            data = _parse_json_text(stream)
            if data is not None:
                return data
        self.fail("no JSON in stdout=%r stderr=%r"
                  % (proc.stdout[:500], proc.stderr[:500]))


# ---------------- 1. select_prunable_jobs ----------------

class TestSelectPrunableRound6(_CtlRound6TestCase):
    def _select(self, jobs, now=NOW_FIXED, max_age=MAX_AGE):
        self.require("select_prunable_jobs")
        return self.ctl.select_prunable_jobs(jobs, now, max_age)

    @staticmethod
    def _job(jid, status="completed", **fields):
        job = {"job_id": jid, "status": status}
        job.update(fields)
        return job

    def test_select_terminal_old_kept_age_correct(self):
        old = self._job("job-old", finished_epoch=NOW_FIXED - 40 * DAY)
        result = self._select([old])
        self.assertEqual(len(result), 1, "result=%r" % (result,))
        self.assertEqual(result[0].get("job_id"), "job-old", "result=%r" % (result,))
        self.assertEqual(result[0].get("status"), "completed")
        self.assertEqual(result[0].get("age_sec"), 40 * DAY,
                         "age_sec must be now-finished_epoch: %r" % (result,))
        # Contract says copies: the input dict must not gain age_sec.
        self.assertIsNot(result[0], old)
        self.assertNotIn("age_sec", old)

    def test_select_terminal_new_dropped(self):
        new = self._job("job-new", finished_epoch=NOW_FIXED - 10 * DAY)
        self.assertEqual(self._select([new]), [], "young terminal job must be kept")

    def test_select_running_old_dropped(self):
        running = self._job("job-running", status="running",
                            finished_epoch=NOW_FIXED - 40 * DAY,
                            updated_epoch=NOW_FIXED - 40 * DAY)
        self.assertEqual(self._select([running]), [],
                         "non-terminal (running) jobs must never be prunable")

    def test_select_boundary_age_equal_max_dropped(self):
        edge = self._job("job-edge", finished_epoch=NOW_FIXED - MAX_AGE)
        self.assertEqual(self._select([edge]), [],
                         "age == max_age must be dropped (strict >): %r" % (edge,))
        over = self._job("job-over", finished_epoch=NOW_FIXED - MAX_AGE - 1)
        result = self._select([over])
        self.assertEqual([j.get("job_id") for j in result], ["job-over"],
                         "age == max_age+1 must be kept: %r" % (result,))

    def test_select_missing_epochs_bad_ts_skipped(self):
        missing = self._job("job-missing")  # no epochs, no timestamps
        bad_ts = self._job("job-badts", finished_at="not-a-timestamp",
                           updated_at="also-bad")
        result = self._select([missing, bad_ts])
        self.assertEqual(result, [],
                         "unparseable/missing epochs must be skipped: %r" % (result,))

    def test_select_unsafe_id_skipped(self):
        unsafe = self._job("../x", finished_epoch=NOW_FIXED - 40 * DAY)
        result = self._select([unsafe])
        self.assertEqual(result, [], "unsafe job_id ../x must be skipped: %r" % (result,))

    def test_select_non_dict_entry_skipped(self):
        result = self._select([
            "junk", 123, None, ["not-a-dict"],
            self._job("job-old", finished_epoch=NOW_FIXED - 40 * DAY),
        ])
        self.assertEqual([j.get("job_id") for j in result], ["job-old"],
                         "non-dict entries must be skipped, valid kept: %r" % (result,))

    def test_select_order_oldest_first(self):
        newer = self._job("job-35d", finished_epoch=NOW_FIXED - 35 * DAY)
        older = self._job("job-50d", status="failed",
                          finished_epoch=NOW_FIXED - 50 * DAY)
        result = self._select([newer, older])  # input is newest-first
        self.assertEqual([j.get("job_id") for j in result], ["job-50d", "job-35d"],
                         "candidates must be oldest first: %r" % (result,))
        self.assertEqual([j.get("age_sec") for j in result], [50 * DAY, 35 * DAY])

    def test_select_epoch_fallbacks(self):
        # No finished_epoch: fall back to updated_epoch, then to ISO stamps.
        by_updated_epoch = self._job("job-upd-epoch",
                                     updated_epoch=NOW_FIXED - 40 * DAY)
        by_finished_at = self._job("job-fin-at",
                                   finished_at=_iso(NOW_FIXED - 45 * DAY))
        by_updated_at = self._job("job-upd-at", status="cancelled",
                                  updated_at=_iso(NOW_FIXED - 40 * DAY))
        result = self._select([by_finished_at, by_updated_at, by_updated_epoch])
        self.assertEqual([j.get("job_id") for j in result],
                         ["job-fin-at", "job-upd-at", "job-upd-epoch"],
                         "epoch fallbacks must resolve, oldest first: %r" % (result,))

    def test_select_invalid_finished_epoch_falls_back(self):
        # An unparseable finished_epoch must not discard the job: fall back
        # to updated_epoch, then to ISO timestamps.
        by_updated = self._job("job-badfin-upd", finished_epoch="garbage",
                               updated_epoch=NOW_FIXED - 40 * DAY)
        by_iso = self._job("job-badfin-iso", finished_epoch="garbage",
                           updated_at=_iso(NOW_FIXED - 45 * DAY))
        result = self._select([by_updated, by_iso])
        self.assertEqual([j.get("job_id") for j in result],
                         ["job-badfin-iso", "job-badfin-upd"],
                         "invalid finished_epoch must fall back: %r" % (result,))
        self.assertEqual([j.get("age_sec") for j in result],
                         [45 * DAY, 40 * DAY])


# ---------------- 2. prune_jobs (in-process) ----------------

class TestPruneJobsRound6(_CtlRound6TestCase):
    def setUp(self):
        self.require("prune_jobs")
        self._clear_jobs_and_logs()
        self.max_age = 30 * DAY

    def _paths(self, jid):
        return (Path(self.ctl.JOBS_DIR) / ("%s.json" % jid),
                Path(self.ctl.LOGS_DIR) / ("%s.log" % jid))

    def test_prune_jobs_dry_run_touches_nothing(self):
        now = int(time.time())
        self._seed_job_file("job-r6-term", status="completed", epoch=now - 40 * DAY)
        self._seed_job_file("job-r6-run", status="running", epoch=now - 40 * DAY)
        result = self.ctl.prune_jobs(self.max_age, apply=False)
        self.assertIs(result.get("dry_run"), True, "result=%r" % (result,))
        cand_ids = [c.get("job_id") if isinstance(c, dict) else str(c)
                    for c in result.get("candidates") or []]
        self.assertEqual(cand_ids, ["job-r6-term"], "result=%r" % (result,))
        self.assertEqual(result.get("removed"), [], "result=%r" % (result,))
        for jid in ("job-r6-term", "job-r6-run"):
            job_path, log_path = self._paths(jid)
            self.assertTrue(job_path.is_file(), "dry-run must not remove %s" % job_path)
            self.assertTrue(log_path.is_file(), "dry-run must not remove %s" % log_path)

    def test_prune_jobs_apply_removes_terminal_keeps_running(self):
        now = int(time.time())
        self._seed_job_file("job-r6-term", status="completed", epoch=now - 40 * DAY)
        self._seed_job_file("job-r6-run", status="running", epoch=now - 40 * DAY)
        result = self.ctl.prune_jobs(self.max_age, apply=True)
        self.assertIs(result.get("dry_run"), False, "result=%r" % (result,))
        self.assertEqual(result.get("removed"), ["job-r6-term"],
                         "result=%r" % (result,))
        term_job, term_log = self._paths("job-r6-term")
        self.assertFalse(term_job.exists(), "applied prune must unlink %s" % term_job)
        self.assertFalse(term_log.exists(), "applied prune must unlink %s" % term_log)
        run_job, run_log = self._paths("job-r6-run")
        self.assertTrue(run_job.is_file(), "running job file must survive: %s" % run_job)
        self.assertTrue(run_log.is_file(), "running job log must survive: %s" % run_log)

    def test_prune_jobs_apply_missing_log_tolerated(self):
        now = int(time.time())
        self._seed_job_file("job-r6-nolog", status="failed", epoch=now - 40 * DAY,
                            with_log=False)
        job_path, log_path = self._paths("job-r6-nolog")
        self.assertTrue(job_path.is_file())
        self.assertFalse(log_path.exists(), "fixture: log must be absent")
        result = self.ctl.prune_jobs(self.max_age, apply=True)
        self.assertIn("job-r6-nolog", result.get("removed") or [],
                      "missing log must still count as removed: %r" % (result,))
        self.assertFalse(job_path.exists(), "job file must be unlinked: %s" % job_path)
        errors = result.get("errors") or []
        self.assertFalse(any("job-r6-nolog" in str(e) for e in errors),
                         "missing log is ok and must not error: %r" % (errors,))


# ---------------- 3. prune CLI (subprocess) ----------------

class TestPruneCliRound6(_CtlRound6TestCase):
    def setUp(self):
        self._clear_jobs_and_logs()
        now = int(time.time())
        self._seed_job_file("job-r6-cliprune", status="completed",
                            epoch=now - 40 * DAY)

    def test_cli_prune_dry_run_json(self):
        proc = self._run_cli("prune", "--days", "30", "--json")
        self.assertEqual(proc.returncode, 0,
                         "prune CLI missing/failing: rc=%r out=%r err=%r"
                         % (proc.returncode, proc.stdout, proc.stderr))
        data = self._parse_json(proc)
        self.assertIs(data.get("ok"), True, "data=%r" % (data,))
        self.assertIs(data.get("dry_run"), True, "data=%r" % (data,))
        cand_ids = [c.get("job_id") if isinstance(c, dict) else str(c)
                    for c in data.get("candidates") or []]
        self.assertIn("job-r6-cliprune", cand_ids, "data=%r" % (data,))
        self.assertEqual(data.get("removed"), [], "data=%r" % (data,))

    def test_cli_prune_days_zero_exit1(self):
        proc = self._run_cli("prune", "--days", "0", "--json")
        self.assertEqual(proc.returncode, 1,
                         "--days 0 must exit 1: rc=%r out=%r err=%r"
                         % (proc.returncode, proc.stdout, proc.stderr))
        data = self._parse_json(proc)
        self.assertIs(data.get("ok"), False, "data=%r" % (data,))
        self.assertEqual(data.get("error"), "days must be >= 1", "data=%r" % (data,))


# ---------------- CLOUD base ----------------

class _CloudRound6TestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home(".jarvis-cloud-r6-")
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ["JARVIS_VAULTED"] = "1"  # before load: bypass ensure_vault re-exec
        os.environ.pop("ARTEX_BASE_URL", None)
        for key in SECRET_ENV_KEYS:
            os.environ.pop(key, None)
        try:
            cls.cloud = _load_module(CLOUD_PATH, "jarvis_cloud_r6")
            cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r6_cloud")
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
                            "jarvis-cloud missing %r (B6 contract not landed yet?)" % name)


# ---------------- 4. compare_versions / local_ctl_version ----------------

class TestCompareVersionsRound6(_CloudRound6TestCase):
    def test_compare_versions_table(self):
        self.require_cloud("compare_versions")
        cases = [
            (("2.2.0", "2.2.0"), False, False),
            (("2.2.0", "2.1.0"), True, False),
            ((None, "2.1.0"), False, True),
            (("2.2.0", None), False, True),
            (("", "2.2.0"), False, True),
        ]
        for (local, live), drift, unknown in cases:
            with self.subTest(local=local, live=live):
                result = self.cloud.compare_versions(local, live)
                self.assertIsInstance(result, dict, "result=%r" % (result,))
                self.assertEqual(result.get("local"), local, "result=%r" % (result,))
                self.assertEqual(result.get("live"), live, "result=%r" % (result,))
                self.assertIs(result.get("drift"), drift, "result=%r" % (result,))
                self.assertIs(result.get("unknown"), unknown, "result=%r" % (result,))

    def test_local_ctl_version_matches_ctl(self):
        self.require_cloud("local_ctl_version")
        self.assertTrue(hasattr(self.ctl, "CTL_VERSION"))
        version = self.cloud.local_ctl_version()
        self.assertIsInstance(version, str, "local_ctl_version=%r" % (version,))
        self.assertTrue(version, "local_ctl_version must be non-empty")
        self.assertEqual(version, self.ctl.CTL_VERSION,
                         "cloud local_ctl_version must match ctl CTL_VERSION")


# ---------------- 5. cmd_version ----------------

class TestCmdVersionRound6(_CloudRound6TestCase):
    def _run_version(self, live_version):
        self.require_cloud("cmd_version", "find_or_create_daytona", "exec_daytona",
                           "local_ctl_version")
        exec_calls = []

        def fake_exec(proxy, sid, cmd, timeout=120, **kwargs):
            exec_calls.append({"proxy": proxy, "sid": sid, "cmd": cmd,
                               "timeout": timeout, "kwargs": kwargs})
            payload = {"ctl_version": live_version, "ready": True, "checks": {}}
            return {"result": json.dumps(payload), "exitCode": 0}

        buf = io.StringIO()
        exit_code = None
        with mock.patch.object(self.cloud, "find_or_create_daytona",
                               return_value=({"id": "sid-r6"}, "proxy-r6", 0)), \
                mock.patch.object(self.cloud, "exec_daytona", side_effect=fake_exec):
            with contextlib.redirect_stdout(buf):
                try:
                    self.cloud.cmd_version(types.SimpleNamespace(json=True))
                except SystemExit as exc:
                    exit_code = exc.code
        self.assertTrue(exec_calls, "cmd_version must exec healthz on the sandbox")
        for call in exec_calls:
            self.assertEqual(call["timeout"], 60,
                             "healthz exec must use timeout=60: %r" % (call,))
        return exit_code, buf.getvalue()

    def test_cmd_version_drift_json_exit1(self):
        exit_code, out = self._run_version("9.9.9")
        self.assertEqual(exit_code, 1,
                         "version drift must exit 1: rc=%r out=%r" % (exit_code, out[:500]))
        data = _parse_json_text(out)
        self.assertIsNotNone(data, "stdout must be parseable JSON: %r" % out[:500])
        self.assertIs(data.get("drift"), True, "data=%r" % (data,))
        self.assertEqual(data.get("live"), "9.9.9", "data=%r" % (data,))
        self.assertEqual(data.get("local"), self.cloud.local_ctl_version(),
                         "data=%r" % (data,))

    def test_cmd_version_no_drift_exit0(self):
        local = self.cloud.local_ctl_version()
        exit_code, out = self._run_version(local)
        self.assertEqual(exit_code, 0,
                         "matching versions must exit 0: rc=%r out=%r" % (exit_code, out[:500]))
        data = _parse_json_text(out)
        self.assertIsNotNone(data, "stdout must be parseable JSON: %r" % out[:500])
        self.assertIs(data.get("drift"), False, "data=%r" % (data,))
        self.assertEqual(data.get("live"), local, "data=%r" % (data,))


# ---------------- 6. probe_artex ----------------

class _FakeArtexResponse:
    def __init__(self, status=200, body=b"{}"):
        self.status = status
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args, **kwargs):
        return self._body

    def getcode(self):
        return self.status


class TestProbeArtexRound6(_CloudRound6TestCase):
    def _patched_urlopen(self, fake):
        """Patch urllib.request.urlopen globally (cloud's current import
        style); also patch a cloud-level urlopen name if B6 binds one."""
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch("urllib.request.urlopen", side_effect=fake))
        for attr in ("urlopen", "_urlopen"):
            if hasattr(self.cloud, attr):
                try:
                    stack.enter_context(
                        mock.patch.object(self.cloud, attr, side_effect=fake))
                except Exception:
                    pass
        return stack

    @staticmethod
    def _captured_url(captured):
        self_arg = captured[0]
        return getattr(self_arg, "full_url", None) or str(self_arg)

    def test_probe_artex_ok_200(self):
        self.require_cloud("probe_artex")
        captured = []

        def fake_urlopen(url_or_req, timeout=None, **kwargs):
            captured.append(url_or_req)
            return _FakeArtexResponse(status=200)

        with mock.patch.dict(os.environ):
            os.environ.pop("ARTEX_BASE_URL", None)
            with self._patched_urlopen(fake_urlopen):
                result = self.cloud.probe_artex()
        self.assertIs(result.get("reachable"), True, "result=%r" % (result,))
        self.assertEqual(result.get("http_status"), 200, "result=%r" % (result,))
        self.assertIsNone(result.get("error"), "result=%r" % (result,))
        self.assertEqual(len(captured), 1, "urlopen must be called once: %r" % (captured,))
        url = self._captured_url(captured)
        self.assertTrue(url.endswith("/api/ready"), "url=%r" % (url,))
        self.assertEqual(result.get("url"), "http://127.0.0.1:8787/api/ready",
                         "default base must be http://127.0.0.1:8787: %r" % (result,))
        self.assertEqual(url, result.get("url"))

    def test_probe_artex_http_error_401(self):
        self.require_cloud("probe_artex")
        url = "http://127.0.0.1:8787/api/ready"

        def fake_urlopen(url_or_req, timeout=None, **kwargs):
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {},
                                         io.BytesIO(b"{}"))

        with self._patched_urlopen(fake_urlopen):
            result = self.cloud.probe_artex()
        self.assertIs(result.get("reachable"), True,
                      "HTTPError is reachable (server answered): %r" % (result,))
        self.assertEqual(result.get("http_status"), 401, "result=%r" % (result,))

    def test_probe_artex_url_error_down(self):
        self.require_cloud("probe_artex")

        def fake_urlopen(url_or_req, timeout=None, **kwargs):
            raise urllib.error.URLError("down")

        with self._patched_urlopen(fake_urlopen):
            result = self.cloud.probe_artex()
        self.assertIs(result.get("reachable"), False, "result=%r" % (result,))
        self.assertIsNone(result.get("http_status"), "result=%r" % (result,))
        self.assertIn("down", str(result.get("error")),
                      "error must carry the URLError reason: %r" % (result,))

    def test_probe_artex_non_str_base_never_raises(self):
        self.require_cloud("probe_artex")

        def fake_urlopen(url_or_req, timeout=None, **kwargs):
            raise urllib.error.URLError("down")

        with self._patched_urlopen(fake_urlopen):
            result = self.cloud.probe_artex(base_url=12345)
        self.assertIs(result.get("reachable"), False, "result=%r" % (result,))
        self.assertEqual(result.get("url"), "12345/api/ready",
                         "non-str base must be coerced, not raise: %r" % (result,))

    def test_probe_artex_explicit_base_trailing_slash(self):
        self.require_cloud("probe_artex")
        captured = []

        def fake_urlopen(url_or_req, timeout=None, **kwargs):
            captured.append(url_or_req)
            return _FakeArtexResponse(status=200)

        with self._patched_urlopen(fake_urlopen):
            result = self.cloud.probe_artex(base_url="http://127.0.0.1:9999/")
        self.assertEqual(len(captured), 1, "captured=%r" % (captured,))
        url = self._captured_url(captured)
        self.assertEqual(url, "http://127.0.0.1:9999/api/ready",
                         "trailing slash must be stripped, no double slash: %r" % (url,))
        self.assertEqual(result.get("url"), "http://127.0.0.1:9999/api/ready",
                         "result=%r" % (result,))


# ---------------- 7. cmd_briefing quota attach ----------------

def _doctor_fixture_r6():
    return {
        "verdict": "degraded",
        "checks": {
            "auth_ready": True, "state_writable": True, "config_ok": False,
            "heartbeat": {"present": False, "stale": True, "age_sec": 999,
                          "deadman_ping_configured": False},
            "lessons": {"count": 3, "recent": []},
            "stuck_jobs": ["job-r6-stuck"], "stuck_count": 1,
            "failed_jobs": 2, "config_errors": ["unknown config key: 'bogus'"],
        },
        "suggestions": ["Fix config errors"],
        "ctl_version": "2.2.0",
    }


def _healthz_fixture_r6(ready=False):
    return {"checks": {"config_ok": ready, "heartbeat_fresh": ready},
            "ready": ready, "ctl_version": "2.2.0"}


def _status_fixture_r6():
    return {
        "ctl_version": "2.2.0",
        "heartbeat": {"present": True, "stale": False, "age_sec": 12,
                      "deadman_ping_configured": True},
        "jobs_summary": {"total": 3, "running": 1, "completed": 1, "failed": 1},
        "recent_alerts": [{"ts": "2026-12-13T00:00:01Z", "kind": "K1",
                           "message": "x"}],
        "lessons_summary": {"count": 5, "recent": []},
        "stuck_jobs": ["job-r6-stuck"],
    }


class TestCmdBriefingQuotaRound6(_CloudRound6TestCase):
    def test_cmd_briefing_attaches_quota_phone_sessions(self):
        self.require_cloud("cmd_briefing", "find_or_create_daytona", "exec_daytona",
                           "local_colab_usage_and_sessions")
        payloads = {"doctor": _doctor_fixture_r6(),
                    "healthz": _healthz_fixture_r6(ready=False),
                    "status": _status_fixture_r6()}

        def fake_exec(proxy, sid, cmd, timeout=120, **kwargs):
            for label, payload in payloads.items():
                if "%s --json" % label in cmd:
                    return {"result": json.dumps(payload), "exitCode": 0}
            return {"result": "{}", "exitCode": 0}

        buf = io.StringIO()
        exit_code = None
        with mock.patch.object(self.cloud, "find_or_create_daytona",
                               return_value=({"id": "sid-r6"}, "proxy-r6", 0)), \
                mock.patch.object(self.cloud, "exec_daytona", side_effect=fake_exec), \
                mock.patch.object(self.cloud, "local_colab_usage_and_sessions",
                                  return_value={"usage": "BALANCE 0.00 CU",
                                                "sessions": ["s1"]}) as m_local:
            with contextlib.redirect_stdout(buf):
                try:
                    self.cloud.cmd_briefing(types.SimpleNamespace(json=True))
                except SystemExit as exc:
                    exit_code = exc.code
        self.assertEqual(m_local.call_count, 1,
                         "briefing must attach quota via ONE "
                         "local_colab_usage_and_sessions() call: %r" % (m_local.call_count,))
        data = _parse_json_text(buf.getvalue())
        self.assertIsNotNone(data, "stdout must parse as JSON: %r" % buf.getvalue()[:500])
        self.assertEqual(data.get("quota"), "BALANCE 0.00 CU",
                         "summary quota must come from usage: %r" % (data,))
        self.assertEqual(data.get("phone_sessions"), ["s1"],
                         "summary phone_sessions must come from sessions: %r" % (data,))
        self.assertEqual(exit_code, 1,
                         "ready False must still exit 1: rc=%r" % (exit_code,))


# ---------------- 8. cmd_artex ----------------

class TestCmdArtexRound6(_CloudRound6TestCase):
    def _run_artex(self, reachable):
        self.require_cloud("cmd_artex", "probe_artex")
        result = {
            "url": "http://127.0.0.1:8787/api/ready",
            "reachable": reachable,
            "http_status": 200 if reachable else None,
            "error": None if reachable else "down",
        }
        args = types.SimpleNamespace(json=False, base_url=None, url=None,
                                     base=None, timeout=5)
        buf = io.StringIO()
        exit_code = None
        with mock.patch.object(self.cloud, "probe_artex", return_value=result), \
                contextlib.redirect_stdout(buf):
            try:
                self.cloud.cmd_artex(args)
            except SystemExit as exc:
                exit_code = exc.code
        return exit_code

    def test_cmd_artex_reachable_exit0(self):
        self.assertEqual(self._run_artex(True), 0,
                         "reachable ARTEX must exit 0")

    def test_cmd_artex_unreachable_exit1(self):
        self.assertEqual(self._run_artex(False), 1,
                         "unreachable ARTEX must exit 1")


# ---------------- 9. cmd_prune (cloud) ----------------

class TestCmdPruneRound6(_CloudRound6TestCase):
    def _run_prune(self, args):
        self.require_cloud("cmd_prune", "cmd_simple_ctl")
        calls = []

        def fake_simple_ctl(ctl_args, timeout=120, **kwargs):
            calls.append((list(ctl_args), timeout))

        with mock.patch.object(self.cloud, "cmd_simple_ctl",
                               side_effect=fake_simple_ctl):
            self.cloud.cmd_prune(args)
        return calls

    def test_cmd_prune_builds_args_with_options(self):
        calls = self._run_prune(types.SimpleNamespace(days=7, apply=True, json=True))
        self.assertEqual(calls, [(["prune", "--days", "7", "--apply", "--json"], 60)],
                         "cmd_prune must build [--days 7 --apply --json] with timeout 60: %r"
                         % (calls,))

    def test_cmd_prune_defaults(self):
        calls = self._run_prune(types.SimpleNamespace(days=None, apply=False, json=False))
        self.assertEqual(calls, [(["prune"], 60)],
                         "cmd_prune defaults must be bare ['prune'] with timeout 60: %r"
                         % (calls,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
