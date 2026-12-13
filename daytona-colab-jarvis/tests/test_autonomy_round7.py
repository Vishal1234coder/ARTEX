"""Offline Round-7 tests: ctl version bump (2.3.0) + jarvis-cloud quota guard.

Contract: CTL_VERSION == "2.3.0"; cloud parse_colab_balance /
check_quota_guard (opt-in JARVIS_MIN_BALANCE_CU brake in cmd_dispatch:
unset -> inert, set + balance below min -> refusal BEFORE any Daytona
call, unparseable balance -> fail-open, invalid env -> config refusal).
Fully offline: local_colab_usage_and_sessions is always mocked.
Isolation pattern copied from rounds 3-5.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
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
    "HOME", "JARVIS_MIN_BALANCE_CU",
)


def _fresh_home(prefix=".jarvis-autonomy-r7-"):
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


class _CtlRound7TestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home()
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ.pop("JARVIS_MIN_BALANCE_CU", None)
        cls.ctl = _load_module(CTL_PATH, "jarvis_ctl_r7")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, "home", ""), ignore_errors=True)
        _restore_env(cls._saved_env)


class TestCtlVersionRound7(_CtlRound7TestCase):
    def test_ctl_version_is_2_3_0(self):
        self.assertEqual(self.ctl.CTL_VERSION, "2.3.0",
                         "CTL_VERSION must be 2.3.0 (R7 bump), got %r"
                         % getattr(self.ctl, "CTL_VERSION", None))


class _CloudRound7TestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        cls.home = _fresh_home(".jarvis-cloud-r7-")
        os.environ["JARVIS_HOME"] = str(cls.home)
        os.environ["XDG_CONFIG_HOME"] = str(cls.home)
        os.environ["HOME"] = str(cls.home)
        os.environ["JARVIS_COLAB_BIN"] = "/bin/false"
        os.environ["JARVIS_VAULTED"] = "1"
        os.environ.pop("JARVIS_MIN_BALANCE_CU", None)
        try:
            cls.cloud = _load_module(CLOUD_PATH, "jarvis_cloud_r7")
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
                            "jarvis-cloud missing %r (R7 contract not landed yet?)" % name)


class TestQuotaGuardHelpersRound7(_CloudRound7TestCase):
    def test_parse_colab_balance_table(self):
        cases = [
            ("Current balance: 0.00 compute units | Usage rate: 0.00/hr | Active assignments: 0", 0.0),
            ("balance: 12.5 CU", 12.5),
            ("BALANCE 3", 3.0),
            ("Balance:100", 100.0),
            ("no balance here", None),
            ("", None),
            (None, None),
            (42, None),
            (["balance: 5"], None),
        ]
        self.require_cloud("parse_colab_balance")
        for text, expected in cases:
            self.assertEqual(self.cloud.parse_colab_balance(text), expected,
                             "parse_colab_balance(%r)" % (text,))

    def test_guard_unset_env_inert_and_helper_not_called(self):
        self.require_cloud("check_quota_guard")
        with mock.patch.object(self.cloud, "local_colab_usage_and_sessions") as helper:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("JARVIS_MIN_BALANCE_CU", None)
                self.assertIsNone(self.cloud.check_quota_guard())
            helper.assert_not_called()

    def test_guard_below_minimum_refuses(self):
        with mock.patch.object(self.cloud, "local_colab_usage_and_sessions",
                               return_value={"usage": "Current balance: 0.00 compute units",
                                             "sessions": None}):
            with mock.patch.dict(os.environ, {"JARVIS_MIN_BALANCE_CU": "5"}):
                refusal = self.cloud.check_quota_guard()
        self.assertIsNotNone(refusal)
        self.assertIn("quota_below_minimum", refusal)

    def test_guard_above_minimum_passes(self):
        with mock.patch.object(self.cloud, "local_colab_usage_and_sessions",
                               return_value={"usage": "balance: 12.5 CU", "sessions": None}):
            with mock.patch.dict(os.environ, {"JARVIS_MIN_BALANCE_CU": "5"}):
                self.assertIsNone(self.cloud.check_quota_guard())

    def test_guard_unparseable_balance_fail_open(self):
        with mock.patch.object(self.cloud, "local_colab_usage_and_sessions",
                               return_value={"usage": "weird output", "sessions": None}):
            with mock.patch.dict(os.environ, {"JARVIS_MIN_BALANCE_CU": "5"}):
                self.assertIsNone(self.cloud.check_quota_guard())

    def test_guard_invalid_env_refuses_config(self):
        with mock.patch.dict(os.environ, {"JARVIS_MIN_BALANCE_CU": "abc"}):
            refusal = self.cloud.check_quota_guard()
        self.assertIsNotNone(refusal)
        self.assertIn("invalid JARVIS_MIN_BALANCE_CU", refusal)

    def test_guard_nonfinite_env_refuses_config(self):
        # float() parses nan/inf successfully; the guard must still treat
        # non-finite minima as a config error, never as inert/pass-through.
        for raw in ("nan", "NaN", "inf", "-inf", "Infinity"):
            with self.subTest(raw=raw):
                with mock.patch.dict(os.environ, {"JARVIS_MIN_BALANCE_CU": raw}):
                    refusal = self.cloud.check_quota_guard()
                self.assertIsNotNone(refusal, "env %r must refuse" % (raw,))
                self.assertIn("invalid JARVIS_MIN_BALANCE_CU", refusal)


class TestCmdDispatchQuotaGateRound7(_CloudRound7TestCase):
    def _script_args(self):
        script = self.home / "job_r7.py"
        script.write_text("print('hi')\n", encoding="utf-8")
        return types.SimpleNamespace(script=str(script), workload="cpu",
                                     job_id=None, resume=False,
                                     simulate_drop=False, no_relay=False)

    def test_refusal_before_any_daytona_call(self):
        self.require_cloud("cmd_dispatch", "check_quota_guard")
        find_calls = []

        def fake_find(*args, **kwargs):
            find_calls.append((args, kwargs))
            return ({"id": "sid"}, "proxy", 1)

        buf = io.StringIO()
        with mock.patch.object(self.cloud, "local_colab_usage_and_sessions",
                               return_value={"usage": "balance: 0.00 CU", "sessions": None}), \
                mock.patch.object(self.cloud, "find_or_create_daytona",
                                  side_effect=fake_find), \
                mock.patch.dict(os.environ, {"JARVIS_MIN_BALANCE_CU": "5"}):
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(SystemExit) as cm:
                    self.cloud.cmd_dispatch(self._script_args())
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(find_calls, [], "quota refusal must happen before find_or_create_daytona")
        payload = json.loads(buf.getvalue())
        self.assertIs(payload.get("ok"), False)
        self.assertEqual(payload.get("mode"), "quota-guard")
        self.assertIn("quota_below_minimum", payload.get("error", ""))

    def test_unset_env_passes_guard_to_daytona_stage(self):
        self.require_cloud("cmd_dispatch", "check_quota_guard")

        def boom_find(*args, **kwargs):
            raise RuntimeError("BOUNDARY_REACHED_FIND")

        with mock.patch.object(self.cloud, "find_or_create_daytona", side_effect=boom_find):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("JARVIS_MIN_BALANCE_CU", None)
                with self.assertRaises(RuntimeError) as cm:
                    self.cloud.cmd_dispatch(self._script_args())
        self.assertIn("BOUNDARY_REACHED_FIND", str(cm.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
