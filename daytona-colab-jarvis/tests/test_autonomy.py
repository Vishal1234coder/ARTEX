"""Offline autonomy tests for jarvis-ctl (see autonomy-plan.md, section C).

Fully offline: no Daytona, Colab, or network. Each TestCase class gets a
fresh JARVIS_HOME under $HOME (never the system temp dir) and loads its own
copy of daytona/bin/jarvis-ctl with JARVIS_COLAB_BIN=/bin/false.
CLI tests run the ctl file in a subprocess with the same isolated env.
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

CTL_PATH = Path(__file__).resolve().parents[1] / "daytona" / "bin" / "jarvis-ctl"

ENV_KEYS = (
    "JARVIS_HOME",
    "XDG_CONFIG_HOME",
    "JARVIS_COLAB_BIN",
    "JARVIS_DEADMAN_PING_URL",
    "JARVIS_ALERT_WEBHOOK_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
)

PURE_HELPERS = (
    "parse_iso_epoch",
    "heartbeat_age",
    "is_heartbeat_stale",
    "find_stuck_jobs",
    "lesson_key",
    "merge_lesson",
    "suggest_lessons",
    "is_session_missing",
)

DRILL_CHECKS = (
    "heartbeat_fresh",
    "heartbeat_stale",
    "stuck_detection",
    "lesson_dedup",
    "lesson_suggest",
    "session_missing",
)

HEALTHZ_CHECKS = (
    "state_writable",
    "config_ok",
    "auth_ready",
    "heartbeat_fresh",
    "disk_ok",
    "mem_ok",
)


def _fresh_home():
    """Fresh directory under $HOME (never the system temp dir)."""
    return Path(tempfile.mkdtemp(prefix=".jarvis-autonomy-test-", dir=str(Path.home())))


def _load_ctl(home):
    """Load jarvis-ctl with isolated env set BEFORE import-time path capture."""
    saved = {k: os.environ.get(k) for k in ENV_KEYS}
    os.environ["JARVIS_HOME"] = str(home)
    os.environ["XDG_CONFIG_HOME"] = str(home)
    os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
    os.environ.pop("JARVIS_DEADMAN_PING_URL", None)
    os.environ.pop("JARVIS_ALERT_WEBHOOK_URL", None)
    os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
    try:
        name = "jarvis_ctl_test_" + uuid.uuid4().hex[:12]
        loader = importlib.machinery.SourceFileLoader(name, str(CTL_PATH))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _job_id(job):
    return job.get("job_id") or job.get("id")


def _record(kind, text, count=1, epoch=100, job_id="job-1", source="auto", ctl=None):
    rec = {
        "kind": kind,
        "text": text,
        "count": count,
        "ts": _iso(epoch),
        "epoch": epoch,
        "job_id": job_id,
        "source": source,
    }
    if ctl is not None:
        rec["key"] = ctl.lesson_key(kind, text)
    return rec


def _extract_records(payload):
    """Best-effort list extraction from list/lessons/suggestions-shaped JSON."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("lessons", "suggestions", "results", "items", "records", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return []


def _find_stale(payload):
    """Recursively find a 'stale' boolean in heartbeat JSON (top-level preferred)."""
    if isinstance(payload, dict):
        if "stale" in payload:
            return payload["stale"]
        for value in payload.values():
            found = _find_stale(value)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_stale(value)
            if found is not None:
                return found
    return None


def _check_ok(value):
    if isinstance(value, dict):
        return bool(value.get("ok"))
    return bool(value)


class _CtlTestCase(unittest.TestCase):
    """Fresh JARVIS_HOME + freshly loaded ctl module per TestCase class."""

    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home()
        try:
            cls.ctl = _load_ctl(cls.home)
        except Exception:
            shutil.rmtree(cls.home, ignore_errors=True)
            raise
        # Keep direct (in-process) calls offline too: no dead-man ping / webhook.
        for key in ("JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
                    "GOOGLE_APPLICATION_CREDENTIALS"):
            os.environ.pop(key, None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)
        for key, value in cls._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def require(self, *names):
        for name in names:
            self.assertTrue(
                hasattr(self.ctl, name),
                "jarvis-ctl is missing %r (Agent A contract not landed yet?)" % name,
            )


class TestPureHelpers(_CtlTestCase):
    def test_contract_surface(self):
        self.require(*PURE_HELPERS)
        self.require("touch_heartbeat", "read_heartbeat", "heartbeat_status",
                     "load_lessons", "record_lesson",
                     "HEARTBEAT_PATH", "LESSONS_PATH", "STATE_DIR", "DEFAULT_CONFIG")
        cfg = self.ctl.DEFAULT_CONFIG
        self.assertEqual(cfg.get("heartbeat_stale_sec"), 180)
        self.assertEqual(cfg.get("stuck_job_sec"), 3600)
        self.assertEqual(cfg.get("deadman_ping_env"), "JARVIS_DEADMAN_PING_URL")
        self.assertEqual(cfg.get("min_disk_free_gb"), 0.25)
        self.assertEqual(Path(self.ctl.HEARTBEAT_PATH).name, "heartbeat.json")
        self.assertEqual(Path(self.ctl.HEARTBEAT_PATH).parent, Path(self.ctl.STATE_DIR))
        self.assertEqual(Path(self.ctl.LESSONS_PATH).name, "lessons.jsonl")
        self.assertEqual(Path(self.ctl.LESSONS_PATH).parent, Path(self.ctl.STATE_DIR))

    def test_parse_iso_epoch_roundtrip(self):
        self.require("parse_iso_epoch")
        for epoch in (1700000000, 0, 1767225600):
            with self.subTest(epoch=epoch):
                self.assertEqual(self.ctl.parse_iso_epoch(_iso(epoch)), epoch)
        self.assertEqual(self.ctl.parse_iso_epoch("1970-01-01T00:00:00Z"), 0)

    def test_parse_iso_epoch_invalid(self):
        self.require("parse_iso_epoch")
        for bad in ("not-a-date", "", "2026-13-45T99:99:99Z", None):
            with self.subTest(bad=repr(bad)):
                self.assertIsNone(self.ctl.parse_iso_epoch(bad))

    def test_heartbeat_age(self):
        self.require("heartbeat_age")
        self.assertEqual(self.ctl.heartbeat_age(1000, 900), 100)
        self.assertEqual(self.ctl.heartbeat_age(1000, 1000), 0)
        self.assertEqual(self.ctl.heartbeat_age(2000, 500), 1500)
        for falsy in (None, 0, ""):
            with self.subTest(hb_epoch=repr(falsy)):
                self.assertIsNone(self.ctl.heartbeat_age(1000, falsy))

    def test_is_heartbeat_stale(self):
        self.require("is_heartbeat_stale")
        self.assertIs(self.ctl.is_heartbeat_stale(None, 180), True)
        self.assertIs(self.ctl.is_heartbeat_stale(None, 0), True)
        self.assertIs(self.ctl.is_heartbeat_stale(0, 180), False)
        self.assertIs(self.ctl.is_heartbeat_stale(10, 180), False)
        self.assertIs(self.ctl.is_heartbeat_stale(179, 180), False)
        self.assertIs(self.ctl.is_heartbeat_stale(181, 180), True)
        self.assertIs(self.ctl.is_heartbeat_stale(3600, 180), True)

    def test_find_stuck_jobs_selection(self):
        self.require("find_stuck_jobs")
        now = 1700000000
        jobs = [
            {"job_id": "old-running", "id": "old-running", "status": "running",
             "updated_epoch": now - 7200},
            {"job_id": "fresh-running", "id": "fresh-running", "status": "running",
             "updated_epoch": now - 10},
            {"job_id": "old-completed", "id": "old-completed", "status": "completed",
             "updated_epoch": now - 7200},
            {"job_id": "old-queued-iso", "id": "old-queued-iso", "status": "queued",
             "updated_at": _iso(now - 7200)},
            {"job_id": "old-preflight", "id": "old-preflight", "status": "preflight",
             "updated_epoch": now - 7201},
            {"job_id": "bad-date", "id": "bad-date", "status": "running",
             "updated_at": "not-a-date"},
            {"job_id": "no-date", "id": "no-date", "status": "running"},
            {"job_id": "old-failed", "id": "old-failed", "status": "failed",
             "updated_epoch": now - 99999},
        ]
        stuck = self.ctl.find_stuck_jobs(jobs, now, 3600)
        self.assertIsInstance(stuck, list)
        self.assertEqual({_job_id(j) for j in stuck},
                         {"old-running", "old-queued-iso", "old-preflight"})
        for job in stuck:
            with self.subTest(job=_job_id(job)):
                self.assertIn("age_sec", job)
                self.assertGreaterEqual(int(job["age_sec"]), 3600)
        by_id = {_job_id(j): j for j in stuck}
        self.assertEqual(int(by_id["old-running"]["age_sec"]), 7200)
        self.assertEqual(int(by_id["old-queued-iso"]["age_sec"]), 7200)
        # Pure helper: input records must not be mutated.
        for job in jobs:
            self.assertNotIn("age_sec", job)

    def test_find_stuck_jobs_empty(self):
        self.require("find_stuck_jobs")
        self.assertEqual(self.ctl.find_stuck_jobs([], 1700000000, 3600), [])

    def test_lesson_key_normalization(self):
        self.require("lesson_key")
        k1 = self.ctl.lesson_key("egress", "Egress reset needed")
        k2 = self.ctl.lesson_key("egress", "  egress   RESET \t needed  ")
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, self.ctl.lesson_key("session_lost", "egress reset needed"))
        self.assertEqual(len(k1), 64)
        self.assertTrue(all(c in "0123456789abcdef" for c in k1.lower()))

    def test_merge_lesson_dedup_case_whitespace(self):
        self.require("lesson_key", "merge_lesson")
        base = [_record("egress", "Egress reset needed", epoch=100,
                        job_id="job-1", ctl=self.ctl)]
        new = _record("egress", "  egress   RESET  needed  ", epoch=200,
                      job_id="job-2", ctl=self.ctl)
        merged, did_merge = self.ctl.merge_lesson(base, new)
        self.assertIs(did_merge, True)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].get("count"), 2)
        self.assertEqual(merged[0].get("epoch"), 200)
        self.assertEqual(merged[0].get("job_id"), "job-2")
        # Pure: the input list/record must be untouched.
        self.assertEqual(len(base), 1)
        self.assertEqual(base[0].get("count"), 1)
        self.assertEqual(base[0].get("epoch"), 100)

    def test_merge_lesson_dedup_without_stored_key(self):
        self.require("merge_lesson")
        base = [_record("egress", "Egress reset needed", epoch=100, job_id="job-1")]
        new = _record("egress", "egress reset needed", epoch=300, job_id="job-3")
        merged, did_merge = self.ctl.merge_lesson(base, new)
        self.assertIs(did_merge, True)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].get("count"), 2)

    def test_merge_lesson_different_kind_appends(self):
        self.require("lesson_key", "merge_lesson")
        base = [_record("egress", "Egress reset needed", epoch=100, ctl=self.ctl)]
        new = _record("session_lost", "egress reset needed", epoch=200, ctl=self.ctl)
        merged, did_merge = self.ctl.merge_lesson(base, new)
        self.assertIs(did_merge, False)
        self.assertEqual(len(merged), 2)
        self.assertEqual({r.get("kind") for r in merged}, {"egress", "session_lost"})

    def _suggest_fixtures(self):
        return [
            _record("egress", "egress reset needed when the colab proxy drops",
                    count=3, epoch=300, job_id="job-e", ctl=self.ctl),
            _record("session_lost", "session lost during a long dispatch",
                    count=5, epoch=400, job_id="job-s", ctl=self.ctl),
            _record("job_failed", "job failed due to a hard timeout",
                    count=1, epoch=200, job_id="job-f", ctl=self.ctl),
        ]

    def test_suggest_lessons_ranking(self):
        self.require("suggest_lessons")
        records = self._suggest_fixtures()
        for query in ("egress reset", "EGRESS RESET", "egress"):
            with self.subTest(query=query):
                result = self.ctl.suggest_lessons(records, query)
                self.assertTrue(result, "expected a suggestion for %r" % query)
                top = result[0]
                self.assertIn("egress", (top.get("text") or "").lower())
                self.assertIn("reset", (top.get("text") or "").lower())

    def test_suggest_lessons_no_match_and_limit(self):
        self.require("suggest_lessons")
        records = self._suggest_fixtures()
        self.assertEqual(self.ctl.suggest_lessons(records, "quantum zebra xylophone"), [])
        limited = self.ctl.suggest_lessons(
            records, "egress reset session lost job failed", limit=1)
        self.assertEqual(len(limited), 1)
        self.assertEqual(self.ctl.suggest_lessons([], "egress reset"), [])

    def test_is_session_missing_truth_table(self):
        self.require("is_session_missing")
        found = {"name": "jarvis-colab", "status": "BUSY"}
        cases = [
            # (expected_active, found, running_count, expected_missing)
            (True, None, 0, True),
            (True, None, 2, True),
            (True, found, 0, False),
            (False, None, 2, True),
            (False, None, 0, False),
            (False, found, 0, False),
            (False, found, 3, False),
            (True, False, 0, True),
            (False, False, 0, False),
        ]
        for expected_active, sessions, running, expected in cases:
            with self.subTest(expected_active=expected_active,
                              found=bool(sessions), running=running):
                self.assertIs(
                    self.ctl.is_session_missing(expected_active, sessions, running),
                    expected,
                )


class TestStores(_CtlTestCase):
    def test_touch_and_read_heartbeat(self):
        self.require("touch_heartbeat", "read_heartbeat", "heartbeat_status")
        with mock.patch.dict(os.environ):
            os.environ.pop("JARVIS_DEADMAN_PING_URL", None)
            self.ctl.touch_heartbeat(source="test")
            hb = self.ctl.read_heartbeat()
            self.assertIsInstance(hb, dict)
            self.assertTrue(hb.get("epoch") or hb.get("ts"))
            status = self.ctl.heartbeat_status()
            self.assertIs(status.get("present"), True)
            self.assertIs(status.get("stale"), False)
            self.assertIsNotNone(status.get("age_sec"))
            self.assertLess(int(status["age_sec"]), 60)

    def test_record_lesson_dedup_count_and_persistence(self):
        self.require("record_lesson", "load_lessons", "LESSONS_PATH", "STATE_DIR")
        self.ctl.record_lesson("egress", "Egress reset needed", job_id="job-1")
        self.ctl.record_lesson("egress", "  egress   RESET  needed ", job_id="job-2")
        # Filter to this test's lesson: other tests in this class share the
        # class home, so global counts are order-dependent.
        def _is_egress_reset(rec):
            return " ".join((rec.get("text") or "").lower().split()) == "egress reset needed"

        loaded = [r for r in self.ctl.load_lessons() if _is_egress_reset(r)]
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].get("count"), 2)
        self.assertEqual(loaded[0].get("kind"), "egress")
        self.assertEqual(loaded[0].get("job_id"), "job-2")

        path = Path(getattr(self.ctl, "LESSONS_PATH",
                             Path(self.ctl.STATE_DIR) / "lessons.jsonl"))
        self.assertTrue(path.is_file(), "lessons.jsonl was not written at %s" % path)
        records = [json.loads(ln) for ln in
                   path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        stored_records = [r for r in records if _is_egress_reset(r)]
        self.assertEqual(len(stored_records), 1)
        stored = stored_records[0]
        self.assertEqual(stored.get("count"), 2)
        stored_text = (stored.get("text") or "").lower()
        self.assertIn("egress", stored_text)
        self.assertIn("reset", stored_text)

    def test_record_lesson_different_kind_separate(self):
        self.require("record_lesson", "load_lessons")
        self.ctl.record_lesson("egress", "same text here", job_id="job-1")
        self.ctl.record_lesson("session_lost", "same text here", job_id="job-2")
        # Filter to this test's text: other tests in this class share the home.
        loaded = [r for r in self.ctl.load_lessons()
                  if " ".join((r.get("text") or "").lower().split()) == "same text here"]
        self.assertEqual(len(loaded), 2)
        self.assertEqual({r.get("kind") for r in loaded}, {"egress", "session_lost"})

    def test_lessons_file_permissions_0600(self):
        self.require("record_lesson", "LESSONS_PATH")
        self.ctl.record_lesson("egress", "permission check lesson", job_id="job-1")
        mode = Path(self.ctl.LESSONS_PATH).stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)


class TestCLI(_CtlTestCase):
    def run_cli(self, *args, timeout=90):
        env = dict(os.environ)
        env["JARVIS_HOME"] = str(self.home)
        env["XDG_CONFIG_HOME"] = str(self.home)
        env["JARVIS_COLAB_BIN"] = "/bin/false"
        for key in ("JARVIS_DEADMAN_PING_URL", "JARVIS_ALERT_WEBHOOK_URL",
                    "GOOGLE_APPLICATION_CREDENTIALS"):
            env.pop(key, None)
        try:
            return subprocess.run(
                [sys.executable, str(CTL_PATH), *args],
                capture_output=True, text=True, env=env, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            self.fail("CLI %r timed out after %ss (stdout=%r stderr=%r)"
                      % (args, timeout, exc.stdout, exc.stderr))

    def parse_json(self, proc, *args):
        try:
            return json.loads(proc.stdout)
        except Exception as exc:
            self.fail("CLI %r rc=%s did not print JSON: %s\nstdout=%r\nstderr=%r"
                      % (args, proc.returncode, exc, proc.stdout[:2000], proc.stderr[:2000]))

    def test_drill_offline(self):
        proc = self.run_cli("drill", "--offline")
        self.assertEqual(proc.returncode, 0,
                         "drill --offline rc=%s\nstdout=%r\nstderr=%r"
                         % (proc.returncode, proc.stdout[:2000], proc.stderr[:2000]))
        payload = self.parse_json(proc, "drill")
        self.assertIs(payload.get("ok"), True)
        checks = payload.get("checks") or {}
        for name in DRILL_CHECKS:
            with self.subTest(check=name):
                self.assertIn(name, checks)
                self.assertTrue(_check_ok(checks[name]),
                                "drill check %s not ok: %r" % (name, checks.get(name)))

    def test_lessons_add_list_suggest(self):
        text = "egress reset after session drop qzxw"
        add = self.run_cli("lessons", "add", "--kind", "session_lost", "--text", text)
        self.assertEqual(add.returncode, 0,
                         "lessons add rc=%s\nstdout=%r\nstderr=%r"
                         % (add.returncode, add.stdout[:2000], add.stderr[:2000]))

        listing = self.run_cli("lessons", "list", "--json")
        self.assertEqual(listing.returncode, 0,
                         "lessons list rc=%s\nstdout=%r\nstderr=%r"
                         % (listing.returncode, listing.stdout[:2000], listing.stderr[:2000]))
        payload = self.parse_json(listing, "lessons", "list")
        self.assertIn("egress reset", json.dumps(payload).lower())
        records = _extract_records(payload)
        if records:
            self.assertTrue(
                any("egress reset" in (r.get("text") or "").lower()
                    for r in records if isinstance(r, dict)),
                "added lesson missing from lessons list: %r" % (payload,),
            )

        suggest = self.run_cli("lessons", "suggest", "--for", "egress reset", "--json")
        self.assertEqual(suggest.returncode, 0,
                         "lessons suggest rc=%s\nstdout=%r\nstderr=%r"
                         % (suggest.returncode, suggest.stdout[:2000], suggest.stderr[:2000]))
        spayload = self.parse_json(suggest, "lessons", "suggest")
        self.assertIn("egress reset", json.dumps(spayload).lower())
        srecords = _extract_records(spayload)
        if srecords:
            top = srecords[0]
            self.assertIsInstance(top, dict)
            self.assertIn("egress", (top.get("text") or "").lower())

    def test_heartbeat_touch_then_fresh(self):
        touch = self.run_cli("heartbeat", "--touch", "--json")
        self.assertEqual(touch.returncode, 0,
                         "heartbeat --touch rc=%s\nstdout=%r\nstderr=%r"
                         % (touch.returncode, touch.stdout[:2000], touch.stderr[:2000]))
        touched = self.parse_json(touch, "heartbeat", "--touch")
        self.assertIs(_find_stale(touched), False)

        check = self.run_cli("heartbeat", "--json")
        self.assertEqual(check.returncode, 0,
                         "heartbeat (fresh) rc=%s\nstdout=%r\nstderr=%r"
                         % (check.returncode, check.stdout[:2000], check.stderr[:2000]))
        payload = self.parse_json(check, "heartbeat")
        self.assertIs(_find_stale(payload), False)

    def test_healthz_json_shape(self):
        proc = self.run_cli("healthz", "--json")
        self.assertIn(proc.returncode, (0, 1),
                      "healthz rc=%s\nstdout=%r\nstderr=%r"
                      % (proc.returncode, proc.stdout[:2000], proc.stderr[:2000]))
        payload = self.parse_json(proc, "healthz")
        self.assertIn("ready", payload)
        self.assertIn("checks", payload)
        self.assertIsInstance(payload["checks"], dict)
        for name in HEALTHZ_CHECKS:
            with self.subTest(check=name):
                self.assertIn(name, payload["checks"])

    def test_doctor_json_shape(self):
        proc = self.run_cli("doctor", "--json")
        self.assertIn(proc.returncode, (0, 1),
                      "doctor rc=%s\nstdout=%r\nstderr=%r"
                      % (proc.returncode, proc.stdout[:2000], proc.stderr[:2000]))
        payload = self.parse_json(proc, "doctor")
        self.assertIn(payload.get("verdict"), ("ok", "degraded", "critical"))
        self.assertIsInstance(payload.get("suggestions"), list)
        checks = payload.get("checks") or {}
        self.assertIsInstance(checks, dict)
        for name in ("heartbeat", "lessons", "stuck_jobs"):
            with self.subTest(check=name):
                self.assertIn(name, checks)

    def test_status_json_keys(self):
        proc = self.run_cli("status", "--json")
        self.assertEqual(proc.returncode, 0,
                         "status rc=%s\nstdout=%r\nstderr=%r"
                         % (proc.returncode, proc.stdout[:2000], proc.stderr[:2000]))
        payload = self.parse_json(proc, "status")
        for key in ("heartbeat", "lessons_summary", "stuck_jobs"):
            with self.subTest(key=key):
                self.assertIn(key, payload)
        summary = payload.get("lessons_summary")
        if isinstance(summary, dict):
            self.assertIn("count", summary)
        self.assertIsInstance(payload.get("stuck_jobs"), list)


if __name__ == "__main__":
    unittest.main(verbosity=2)
