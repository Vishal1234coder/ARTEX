#!/usr/bin/env python3
"""Phone RAM guard (root). Implements the Jarvis-memory rule: when MemAvailable
drops below threshold (default 500 MB), force-stop the largest PSS third-party
background apps whose oom_score_adj >= 400 (cached). Never touches: foreground
apps (all displays), ai.antigem, systemui, launcher, IME, deviceidle-whitelisted
packages, or anything with oom_adj < 400 / unreadable.

Usage: ram-guard.py [--dry-run]   (dry-run evaluates candidates regardless of
threshold and never stops anything; used for testing.)
Env: RAMGUARD_THRESHOLD_MB (default 500), RAMGUARD_MAX_STOP (default 3)
Log: ~/jarvis-phone/ram-guard.log (rotated to ram-guard.log.1 at >1MB)
Exit: 1 if MemAvailable unreadable, any su enumeration failure (foreground/PSS;
      non-dry-run aborts stops), or any STOP-FAILED (non-dry-run); else 0.
      Dry-run enumeration failures log WARN and continue. Resolve/IME su
      failures always log WARN only. A second instance while the flock is
      held logs and exits 0.
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except Exception:  # pragma: no cover - non-POSIX fallback (no-lock)
    fcntl = None

HOME = Path.home()
LOG = HOME / "jarvis-phone" / "ram-guard.log"
LOCK_PATH = HOME / "jarvis-phone" / "ram-guard.lock"
RELAY_LEASE = HOME / "jarvis-phone" / "relay-lease.json"
RELAY_LEASE_MAX_AGE_SEC = 21600
PKG_RE = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+$")
PSS_RE = re.compile(r"^\s*([\d,]+)K:\s+(\S+)\s+\(pid\s+(\d+)")
FG_RE = re.compile(r"topResumedActivity=\S+\s+\S+\s+([A-Za-z0-9_.]+)/")

ALWAYS_EXCLUDE = {
    "ai.antigem", "android", "com.android.systemui", "system",
    "moe.shizuku.privileged.api", "com.android.launcher3",
}

_LOCK_FH = None


class _EnumerationError(RuntimeError):
    """A foreground/PSS su enumeration failed; stopping would be unsafe."""


def log(msg):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    try:
        if LOG.is_file() and LOG.stat().st_size > 1_000_000:
            LOG.replace(Path(str(LOG) + ".1"))
    except Exception:
        pass
    line = f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}"
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def su(cmd, timeout=60):
    try:
        r = subprocess.run(["su", "-c", cmd], capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or "", r.stderr or ""
    except Exception as e:
        return 1, "", str(e)


def mem_available_mb():
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except Exception:
        pass
    return None


def foreground_packages():
    pkgs = set()
    rc, out, err = su("dumpsys activity activities")
    if rc != 0:
        raise _EnumerationError(
            f"foreground enumeration su failed rc={rc} {(err or '').strip()[:200]}")
    pkgs.update(FG_RE.findall(out))
    return pkgs


def _pid_alive(pid):
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False
    return True


def relay_lease_active(now_epoch=None):
    """True while a fresh relay lease (<21600s) names a live pid."""
    try:
        data = json.loads(RELAY_LEASE.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    epoch = data.get("epoch", data.get("updated_epoch"))
    try:
        epoch = int(epoch)
    except Exception:
        return False
    now = int(time.time()) if now_epoch is None else int(now_epoch)
    if now - epoch > RELAY_LEASE_MAX_AGE_SEC:
        return False
    return _pid_alive(data.get("pid"))


# Alias (honoured spelling) for callers/tests.
relay_lease_honoured = relay_lease_active


def relay_lease_protected():
    return {"com.termux"} if relay_lease_active() else set()


def extra_protected():
    pkgs = set(ALWAYS_EXCLUDE)
    rc, out, err = su("cmd package resolve-activity --brief -a android.intent.action.MAIN "
                      "-c android.intent.category.HOME")
    if rc != 0:
        log(f"WARN extra_protected su failed resolve-activity rc={rc} {err.strip()[:200]}")
        out = out or ""
    for line in out.splitlines():
        line = line.strip()
        if "/" in line and line[0:1].isalpha():
            pkgs.add(line.split("/")[0])
    rc, out, err = su("settings get secure default_input_method")
    if rc != 0:
        log(f"WARN extra_protected su failed default_input_method rc={rc} {err.strip()[:200]}")
        out = out or ""
    ime = out.strip()
    if "/" in ime:
        pkgs.add(ime.split("/")[0])
    rc, out, err = su("dumpsys deviceidle whitelist")
    if rc != 0:
        log(f"WARN extra_protected su failed deviceidle-whitelist rc={rc} {err.strip()[:200]}")
        out = out or ""
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        if "," in line:
            # deviceidle whitelist format: type,pkg,uid (e.g. user,ai.antigem,10197)
            parts = line.split(",")
            if len(parts) >= 2 and PKG_RE.match(parts[1].strip()):
                pkgs.add(parts[1].strip())
        elif PKG_RE.match(line):
            pkgs.add(line)
    pkgs.update(relay_lease_protected())
    return pkgs


def pss_candidates():
    rc, out, err = su("dumpsys meminfo")
    if rc != 0:
        raise _EnumerationError(
            f"pss enumeration su failed rc={rc} {(err or '').strip()[:200]}")
    cands = []
    in_section = False
    for line in out.splitlines():
        if line.startswith("Total PSS by process:"):
            in_section = True
            continue
        if in_section:
            if line and not line[0].isspace():
                break
            m = PSS_RE.match(line)
            if m:
                kb = int(m.group(1).replace(",", ""))
                name = m.group(2).split(":")[0]
                cands.append((kb, name, int(m.group(3))))
    return sorted(cands, reverse=True)


def oom_adj(pid):
    try:
        return int(Path(f"/proc/{pid}/oom_score_adj").read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _main_inner():
    dry = "--dry-run" in sys.argv
    try:
        threshold = int(os.environ.get("RAMGUARD_THRESHOLD_MB", "500"))
    except Exception:
        threshold = 500
    try:
        max_stop = int(os.environ.get("RAMGUARD_MAX_STOP", "3"))
    except Exception:
        max_stop = 3
    avail = mem_available_mb()
    if avail is None:
        log("ERROR cannot read MemAvailable; aborting")
        return 1
    if avail >= threshold and not dry:
        log(f"ok avail={avail}MB >= threshold={threshold}MB")
        return 0

    try:
        fg = foreground_packages()
    except _EnumerationError as e:
        if dry:
            log(f"WARN enumeration failed (dry-run continuing): {e}")
            fg = set()
        else:
            log(f"ERROR enumeration failed; aborting stops: {e}")
            return 1
    protected = extra_protected() | fg
    stopped, examined = [], 0
    failed = 0
    try:
        _candidates = pss_candidates()
    except _EnumerationError as e:
        if dry:
            log(f"WARN enumeration failed (dry-run continuing): {e}")
            _candidates = []
        else:
            log(f"ERROR enumeration failed; aborting stops: {e}")
            return 1
    for kb, name, pid in _candidates:
        if len(stopped) >= max_stop or examined >= 40:
            break
        if "." not in name or not PKG_RE.match(name):
            continue
        if name in protected or name.startswith("ai.antigem"):
            continue
        adj = oom_adj(pid)
        examined += 1
        if adj is None or adj < 400:
            continue
        if dry:
            log(f"DRY-RUN would-stop pkg={name} pss={kb // 1024}MB pid={pid} oom_adj={adj} avail={avail}MB")
            stopped.append(name)
        else:
            # Recheck foreground/protected right before each stop (stale-snapshot guard).
            try:
                fresh_protected = extra_protected() | foreground_packages()
            except _EnumerationError as e:
                log(f"ERROR enumeration failed on recheck; aborting stops: {e}")
                return 1
            if name in fresh_protected or name.startswith("ai.antigem"):
                log(f"RECHECK-SKIP pkg={name} pss={kb // 1024}MB pid={pid} now protected/foreground")
                continue
            rc, _, err = su(f"am force-stop {name}")
            log(f"{'STOPPED' if rc == 0 else 'STOP-FAILED'} pkg={name} pss={kb // 1024}MB "
                f"pid={pid} oom_adj={adj} avail={avail}MB rc={rc} {err.strip()[:120]}")
            if rc == 0:
                stopped.append(name)
            else:
                failed += 1
    if dry:
        log(f"done avail={avail}MB threshold={threshold}MB dry={dry} examined={examined} "
            f"stopped={len(stopped)} would_stop={len(stopped)} {stopped}")
        return 0
    log(f"done avail={avail}MB threshold={threshold}MB dry={dry} examined={examined} "
        f"stopped={len(stopped)} failed={failed} {stopped}")
    return 1 if failed else 0


def main():
    global _LOCK_FH
    if fcntl is None:
        return _main_inner()
    try:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        _LOCK_FH = open(LOCK_PATH, "a+", encoding="utf-8")
        fcntl.flock(_LOCK_FH.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError):
        log("locked: another ram-guard instance is running; exiting 0")
        try:
            if _LOCK_FH is not None:
                _LOCK_FH.close()
        except Exception:
            pass
        _LOCK_FH = None
        return 0
    except Exception:
        return _main_inner()
    try:
        return _main_inner()
    finally:
        try:
            if _LOCK_FH is not None:
                fcntl.flock(_LOCK_FH.fileno(), fcntl.LOCK_UN)
                _LOCK_FH.close()
        except Exception:
            pass
        _LOCK_FH = None


if __name__ == "__main__":
    sys.exit(main())
