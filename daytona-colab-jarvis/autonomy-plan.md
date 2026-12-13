# Jarvis Autonomy & Learning — shared plan (2026-12-12)

Lead-owned plan. Owner decisions: scope = **both** Jarvises; focus = **autonomy & learning**
(RESEARCH.md P2-4 shadow lesson memory + P0-7 dead-man's switch / self-diagnosis).
Rule: lessons/suggestions are **shadow-only** — recorded and surfaced, NEVER auto-applied
to code/config/dispatch. No outbound publish/send/delete by subagents. One writer per file.

## Contract (names are fixed — tests depend on them)

### A. `daytona/bin/jarvis-ctl` (Agent A, ONLY this file)
New DEFAULT_CONFIG keys: `heartbeat_stale_sec=180`, `stuck_job_sec=3600`,
`deadman_ping_env="JARVIS_DEADMAN_PING_URL"`, `min_disk_free_gb=0.25`.
New paths: `HEARTBEAT_PATH=STATE_DIR/heartbeat.json`, `LESSONS_PATH=STATE_DIR/lessons.jsonl`.

Pure helpers (exact names):
- `parse_iso_epoch(s) -> int|None` (format `%Y-%m-%dT%H:%M:%SZ`, UTC)
- `heartbeat_age(now_epoch, hb_epoch) -> int|None` (None if hb_epoch falsy)
- `is_heartbeat_stale(age_sec, threshold_sec) -> bool` (None age => True)
- `find_stuck_jobs(jobs, now_epoch, threshold_sec) -> list` (status in
  running/queued/preflight; age from `updated_epoch` else parsed `updated_at`;
  copies with `age_sec` added; unparseable skipped)
- `lesson_key(kind, text) -> sha256 hex` of kind + normalized text (strip, collapse
  whitespace, lower)
- `merge_lesson(records, new_record) -> (list, merged_bool)` (pure; same key =>
  count+1, refresh ts/epoch/job_id; else append)
- `suggest_lessons(records, query, limit=5) -> list` (keyword-overlap rank, then
  count desc, then newest; score>0 only)
- `is_session_missing(expected_active, found, running_count) -> bool`

Stateful:
- `touch_heartbeat(source="watchdog")`: write heartbeat.json {ts, epoch, source,
  watchdog_pid}; optional dead-man ping (GET env `deadman_ping_env`, skip if unset
  or startswith `agent-vault:`; record only ping_ok/ping_http, never the URL).
- `read_heartbeat()`, `heartbeat_status(cfg=None) -> {present, age_sec, stale,
  threshold_sec, heartbeat, deadman_ping_configured}`.
- `load_lessons()`, `record_lesson(kind, text, job_id=None, source="auto")`
  (truncate text 500 chars; jsonl rewrite 0600 atomic via tmp+replace; dedup via merge).
- `run_colab`: also catch FileNotFoundError -> `(127, "", str(e))`.

Commands (all print JSON; `--json` accepted everywhere):
- `healthz [--json]`: checks {state_writable, config_ok (never_auto_stop_daytona is
  True), auth_ready, heartbeat_fresh, disk_ok (free > min_disk_free_gb),
  mem_ok (avail > 256MB or unknown)}, plus `ready`. Exit 0 iff ready else 1.
- `heartbeat [--touch|--check] [--json]`: default = check. Exit 1 iff stale.
- `doctor [--json]`: {verdict: ok|degraded|critical, checks:{...healthz checks,
  profile_config_ok, stuck_jobs:[ids], stuck_count, failed_jobs:int,
  heartbeat:{...}, lessons:{count, recent:[last 3]}}, suggestions:[str]}.
  critical = auth_required OR disk_low OR stuck>0 OR (heartbeat present AND stale).
  absent heartbeat => degraded. Suggestions are advice text only (shadow).
  Exit 1 iff critical.
- `lessons list [--tail N] [--json]` | `lessons add --kind K --text T [--job ID]`
  (source=manual) | `lessons suggest --for Q [--limit N] [--json]`.
- `drill [--offline]`: offline = pure-helper fixtures ONLY (no Colab calls):
  heartbeat_fresh, heartbeat_stale, stuck_detection, lesson_dedup, lesson_suggest,
  session_missing. Online adds auth_ready + sessions_reachable (read-only).
  Output {mode, checks:{name:{ok,detail}}, ok}. Exit 0 iff ok. Never creates/stops.
- `watchdog_tick`: touch heartbeat first; use is_session_missing; stuck jobs =>
  JOB_STUCK alert + lesson, at most hourly per job (`last_stuck_alert_epoch` in job
  file); record lessons on session_lost / recovery / final job failure /
  success-after-retry (kind=job_failed/job_recovered/colab_recovered/session_lost).
- `status` payload gains: `heartbeat`, `lessons_summary{count,recent}`,
  `stuck_jobs:[ids]`. Keep existing keys unchanged.

### B. `bin/jarvis-cloud` (Agent B, ONLY this file)
- Fix `cmd_simple_ctl` quoting: use `shlex.join` (import shlex).
- New passthroughs via cmd_simple_ctl: `healthz [--json]`, `doctor [--json]`,
  `heartbeat [--touch|--check] [--json]`, `lessons list|add|suggest ...` (mirror
  ctl args), `drill [--offline]`.
- New `exec <command...>`: exec_daytona with shlex.join, prints result, exits with
  ctl exitCode (for ops like watchdog restart pot. lead uses it; vaulted phone CLI).
- `status` text: add Heartbeat/Lessons/Stuck lines from ctl payload; `--json`
  already flows through `daytona_jarvis`.
- Timeouts: healthz/doctor/heartbeat/lessons 60/60/60/30, drill 180, exec 120.

### C. `tests/test_autonomy.py` + `daytona/config/jarvis-config.json` (Agent C ONLY)
- unittest, runnable offline (no Daytona/Colab/network): set `JARVIS_HOME=<tmp>`,
  `XDG_CONFIG_HOME=<tmp>`, `JARVIS_COLAB_BIN=/bin/false` BEFORE loading jarvis-ctl
  via SourceFileLoader; CLI tests via subprocess sys.executable on the ctl file.
- Cover: pure helpers (age/stale incl. None, stuck selection, merge dedup
  case/whitespace-insensitive, suggest ranking, is_session_missing table),
  record_lesson dedup+count, CLI drill --offline rc0/ok, lessons add/list/suggest,
  heartbeat --touch then fresh, healthz JSON shape (rc 0|1), doctor JSON shape,
  status JSON has heartbeat/lessons_summary/stuck_jobs.
- Config json: add the 4 new keys with the default values above.

## Lead-owned (not subagents)
- Phone Jarvis (jarvis_mcp): create `cloudops` team if live teams empty; append
  dated memory note (autonomy rules + stale-teams correction). Do NOT change
  voice/model settings that contradict live UI values.
- README.md autonomy section + command rows.
- Merge, run tests + py_compile, live verify: `jarvis-cloud backup pre-autonomy`,
  backup new code, `restore` it, `exec` watchdog restart, then
  doctor/healthz/heartbeat/drill/status on live jarvis-host.
- Verification order: tests must pass locally before live deploy.

## Status
- [x] A jarvis-ctl  [x] B jarvis-cloud  [x] C tests/config
- [x] Lead merge + local tests (24/24 pass, py_compile OK; A also fixed getloadavg Android crash)
- [x] Lead live deploy + verify  [x] Phone Jarvis tuning (cloudops team created; memory appended+corrected)
Deploy order: backup pre-autonomy-20261212 -> restore latest (packs new repo code) ->
exec watchdog restart -> doctor/healthz/heartbeat/drill/status live checks.
Live results 2026-12-12: watchdog pid 380->7028 on new code; heartbeat present/fresh;
healthz ready=true; doctor verdict=ok; drill --offline ok=true (6/6);
lessons add/suggest round-trip live (count=1). Post-deploy backup: autonomy-v1-20261212.
Round-2 status (updated post-EGM): A2/B2/C2 DONE, 42/42 tests pass, deployed live
(watchdog pid 7892), relay smoke_round2 SUCCESS via phone relay. Tunnel colab-safe
clobbered by round-2 restore, reconstructed by lead from COLAB-RELAY.md + redeployed
(sessions rc=0, tunneled curl 200) — repo copy now tunnel version.
Findings: (1) stuck `colab new -s sweet` test pid 3606 killed; (2) leftover unnamed
phone Colab session m-s-euw4... stopped (quota burn ended, verified none active);
(3) host loadavg 5-19 is HOST-WIDE kernel load (other tenants): in-container processes
idle, max 39 threads (PID 1) — do not chase as a jarvis-host leak.

---

## Round 2 — gap fixes from audit (2026-12-12, all evidence-verified)

- [ ] A2 `daytona/bin/jarvis-ctl`  [ ] B2 `bin/jarvis-cloud`  [ ] C2 `tests/test_autonomy_round2.py` + config key
- [ ] Lead merge + tests  [ ] Lead live deploy + verify (incl. relay foreign-session smoke if unnamed session present)

### A2 contract (jarvis-ctl ONLY)
1. Config: add `job_exec_timeout_sec=1800` to DEFAULT_CONFIG; dispatch uses it (int-guarded).
2. `_decode_partial(b)`: None->"", str passthrough, bytes decode utf-8/replace.
   `run_colab` TimeoutExpired: return `(124, _decode_partial(e.stdout), _decode_partial(e.stderr) + timeout note)`.
3. `classify_failure(rc, out, err) -> "fatal"|"retryable"`: fatal substrings (lowercased text):
   syntaxerror, indentationerror, modulenotfounderror, importerror, nameerror, typeerror,
   attributeerror, assertionerror, unauthorized, "authentication failed", "invalid api key".
   Simulated-drop error stays retryable. dispatch_job: on rc!=0 set job["failure_class"];
   fatal => write failed job, emit JOB_FAILED, record job_failed lesson (text includes class),
   return immediately (no recover/retry).
4. `runtime_mismatch(requested, hardware) -> bool`: True only when requested in
   {t4,l4,a100,gpu} and hardware (lower) contains "cpu". ensure reuse: compute
   plan=select_runtime(runtime) first; on mismatch stop_colab_session(reason="runtime_mismatch")
   and fall through to creation; on reuse set snap runtime_requested=plan["requested"].
5. watchdog_tick sessions handling: `sessions_unreachable = (rc != 0)`. Always set
   snap last_checked_ts=now, sessions_rc=rc, observed_sessions=len(sessions) if rc==0,
   unnamed_sessions=count(name=="?") if rc==0. unreachable => last_status=
   "sessions_unreachable", save, throttled (hourly, snap last_sessions_unreachable_alert_epoch)
   COLAB_SESSIONS_UNREACHABLE alert, return early-ish (keep stuck/heartbeat fields; no recover).
   rc==0 & not found & not missing => last_status="not_found", save_snapshot (fixes stale).
   Return dict gains sessions_rc/observed_sessions/sessions_unreachable.
6. `_pid_alive(pid)`: False for None/<=0/non-int; os.kill(pid,0): ProcessLookupError->False,
   PermissionError->True, other Exception->False. `_watchdog_alive()`: heartbeat pid else pidfile pid.
   `snapshot_fresh(snap, now_epoch, threshold_sec)`: last_checked>0 and age <= threshold*3.
   _healthz_checks gains watchdog_alive + snapshot_fresh (gates ready). doctor: degraded if
   either false + suggestions; checks.snapshot mini-summary {last_status,last_checked_ts,
   observed_sessions,unnamed_sessions,expected_active}; suggestion when unnamed>0 and
   last_status=="not_found" (unnamed sessions exist but named jarvis-colab not found).
7. record_lesson: hold flock (LESSONS_PATH + ".lock", fcntl guarded) across load-merge-write.

### B2 contract (jarvis-cloud ONLY)
1. `_decode_partial` duplicate; `_phone_colab_run` TimeoutExpired returns decoded partials.
2. `_job_timeout_sec()`: env JARVIS_JOB_TIMEOUT_SEC int-guarded default 1800.
   cmd_dispatch direct exec_daytona timeout = _job_timeout_sec()+120; relay exec timeout = _job_timeout_sec().
   Relay: copy classify_failure (same markers); fatal => break loop immediately (no stop/recreate).
3. Foreign-session ownership: `_ensure_phone_session` info gains created (True only when this call
   ran colab new successfully) / foreign_existing (True when reused a non-jarvis-colab session).
   Helper `_relay_may_stop(session, ensure_info) -> session=="jarvis-colab" or created`.
   Both stop sites in _run_phone_relay (between attempts + final): if not may_stop, skip stop,
   log note / stop_result={"ok":True,"skipped":True,"note":"pre-existing foreign session left running"}.
4. Backup hardening: remove `.config/daytona/key` and `.kaggle/access_token` from the tar path
   list (setup recreates placeholders); `extractall(..., filter="data")` in cmd_backup + cmd_restore.

### C2 contract (tests/test_autonomy_round2.py + config json key ONLY)
Config: add `"job_exec_timeout_sec": 1800` to daytona/config/jarvis-config.json.
Tests (offline, same loader/isolation pattern as round 1; fake keyring for auth-ready):
classify_failure table; runtime_mismatch table; _pid_alive (self/reaped-child/0/None);
snapshot_fresh bounds; _healthz_checks new keys true/false cases; run_colab timeout partial
(fake colab bin script prints JARVIS_CKPT_JSON then sleeps, timeout=1 -> rc124 + ckpt in out);
watchdog_tick mocked: sessions rc=1 => sessions_unreachable, snapshot updated, no SESSION_LOST
alert, recover not called; sessions rc=0 empty => last_status=not_found + fresh; lessons thread
race (8 threads distinct lessons all persisted); dispatch_job mocked: SyntaxError => 1 attempt,
no recover, failure_class fatal; retryable-then-success => completes attempt 2.
Note phone python may lack os.getloadavg — module already guards it (round 1).

---

## Round 3 — EGM round-1 fix wave (2026-12-12)

Source: ~/projects/.egm/review-loop-jarvis-20261212-round1/goldfish_review_report.md (E01-E24).
- [x] A3 jarvis-ctl  [x] B3 jarvis-cloud + phone guards  [x] C3 test_autonomy_round3.py + config
- [x] Lead merge + all tests (78/78; incl. header load-default regression test added by lead after live smoke caught it)
- [x] Lead deploy + live verify: doctor ok ctl 2.1.0 (watchdog pid 8348), artifact smoke SUCCESS direct
  (manifest+fetch to phone verified "artifact-ok-42", session stopped, none active),
  phone-doctor all-PASS live + 30m automation, guard v2 real run OK, weekly backup automation.
  Backups: pre-egm-r3-20261212 (rollback), egm-r3-fix1, egm-r3-final (LATEST, artifacts included, secrets scan precise).
- [ ] EGM round-2 verification (fresh reviewers verify E-fixes) — launched 2026-12-12

### A3 (jarvis-ctl ONLY)
1. CTL_VERSION="2.1.0": in heartbeat_status, cmd_status payload, healthz, doctor payloads.
2. touch_heartbeat(source): pid = pidfile pid if alive else (os.getpid() if source=="watchdog" else None).
   watchdog_tick(source="watchdog") touches at start AND end; --once passes source="once", CLI heartbeat --touch source="manual".
   _pid_is_watchdog(pid): _pid_alive and (/proc/<pid>/cmdline contains "jarvis-ctl" or unreadable).
   _watchdog_alive: any of [pidfile pid, heartbeat pid] passes _pid_is_watchdog.
3. Singleton: _acquire_watchdog_lock() flock EX|NB on state/watchdog.lock (fcntl guarded; None on contention);
   daemon branch exits 1 if lock refused, writes pidfile after acquire, keeps fd in global.
4. Async resume: missing-session branch spawns threading.Thread(daemon=True) per checkpointed job
   (actions resumed_job_async:<jid>); checkpointless running jobs -> failed terminal
   (error session_lost_no_checkpoint, failure_class session_lost, finished stamps, JOB_FAILED alert+lesson job_failed class text).
5. Recovery budget: cfg recovery_budget_per_hour=5; snap recovery_epochs pruned >3600s in tick;
   >=budget -> last_status=recovery_exhausted, save, hourly-throttled RECOVERY_BUDGET_EXHAUSTED alert, skip recover+resume.
6. stop_colab_session: cancel RUNNING jobs only (status running -> cancelled, finished stamps, JOB_CANCELLED alert, lesson job_cancelled stable text);
   expected_active=False only when rc==0 (else last_status=stop_rc_<n>); return cancelled_jobs.
7. _safe_job_id(jid): regex ^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$ and ".." not in jid. dispatch_job validates
   before any write -> {"ok":False,"error":"invalid_job_id: ..."} (+failure_class invalid_job_id).
   Header ckpt filename via repr(f"{jid}.json"). Default jid ms resolution: job-<epoch_ms>.
8. _split_script_prefix(text): consume shebang/coding-cookie/blank/comment/from __future__ lines; header inserted after.
   Header adds jarvis_artifact(path,label=None) printing JARVIS_ARTIFACT_JSON; seed file: write when initial non-empty OR file absent.
   extract_checkpoints: dict-only. New extract_artifacts(stdout)->(list,clean) same strip pattern; dispatch strips both.
9. Preflight compile: read+compile(raw) BEFORE ensure; then compile(wrapped) guard. SyntaxError -> job failed,
   failure_class fatal, lesson, NO ensure call. Ensure failure_class: auth_required/egress_blocked/session_start_failed
   (markers: errno 104, connection reset, colab.research.google.com, colab.googleusercontent.com, /tun/m);
   dispatch records job failure_class from ensure. Retry: recover_colab() result checked -> not ok ends job failed.
10. Stamps: started_epoch at first running; finished_epoch+duration_sec at terminal transitions (ctl dispatch);
    success clears failure_class=None,error=None. Auto-lesson texts stable (no ids): "job failed (fatal)",
    "job failed after retries (retryable)", "job recovered after retry", "job stuck beyond threshold".
11. Artifacts after rc0: for each artifact validate abs path, no ".." segment, startswith /content/;
    download via run_colab(["download","-s",sname,path,local]) local=BASE_DIR/artifacts/<jid>/<sanitized basename>;
    cap 50MB (unlink+error beyond); job artifacts=[{path,label,local_path,size}], artifact_errors=[...]; never fail job.
12. jobs cmd: list [--status][--json] ({jobs,count}), show <jid> (safe-id; missing->error exit1), log <jid> [--lines 200] ({job_id,lines:[...],log_path}).
    py cmd: py --code TEXT [--timeout N=300] ensure cpu session, temp file (no wrap), run_colab exec, JSON {ok,rc,stdout,stderr}, exit rc clamped.
13. load_config validation: _config_errors in cfg; known int keys coerced (bad->default+error), min_disk_free_gb float,
    never_auto_stop_daytona bool, fallback_chain dict-of-nonempty-lists else default; clamps heartbeat>=10,idle>=0,exec>=30,stuck>=60,retries>=1,budget>=1,watchdog>=10.
    Remove default_runtime. healthz config_ok = never_auto_stop is True and no errors. doctor degraded+ suggestion on errors.
    Daemon interval: argparse --interval default None -> cfg watchdog_interval_sec.
14. emit_alert: create 0600 if new (os.open), rotate >5MB to alerts.jsonl.1 before append. JOB_CHECKPOINT details {job_id,checkpoint_keys[:50]} only.
15. alerts --tail<=0 prints nothing; cmd_status corrupt alert lines skipped; jobs recent .get defaults.
16. Snapshot defaults add last_endpoint=None,sessions_rc=None,observed_sessions=None,unnamed_sessions=None.
    doctor: degraded+suggestion when snapshot last_status=="sessions_unreachable"; checks.history
    {total,completed,failed,cancelled,success_rate,median_duration_sec,top_failure_classes} + suggestion if total>500.
17. Help: subparser descriptions + help= on key args (workload values listed, simulate-drop test-only, heartbeat touch side-effect).

### B3 (jarvis-cloud + ~/jarvis-phone/* ONLY)
Cloud:
1. Sync comments ("copied verbatim from jarvis-ctl <fn>") on classify_failure,flags,indicators,regex,_decode_partial,now_iso,extract_artifacts.
2. _ensure_phone_session: unnamed ident=endpoint; gpu-class requested + existing hardware contains cpu -> skip reuse (create path);
   info reused_named (name==jarvis-colab reuse), foreign_existing, created as before.
3. _relay_may_stop: created-only. _phone_stop_session: target ident only (+named-match endpoint when jarvis-colab); no foreign fallback stops.
4. Relay claim: after ensure, upload early job (status running,mode relay,attempt 0,updated_at+updated_epoch) via upload_daytona (best-effort);
   per-attempt progress upload after checkpoint extract; final merge onto FRESH fetched remote job. Watchdog-side filtering is A3#? (ctl excludes mode=relay from missing/idle: ctl running_local) — A3 item 4b: in watchdog missing/idle decisions use non-relay running count (add in A3 scope).
5. Relay artifacts: extract_artifacts copy; after success before stop: validate /content/, download via _phone_colab_run to
   ~/jarvis-phone/relay-artifacts/<jid>/ (cap 50MB), upload_daytona to /home/daytona/jarvis/artifacts/<jid>/; manifest+errors in job; never fail job.
6. Relay lease: write ~/jarvis-phone/relay-lease.json {pid,job_id,session,epoch} after ensure; remove before envelope return.
7. cmd_dispatch: direct timeout=_job_timeout_sec()*3+300; URLError/TimeoutError on direct exec -> relay-eligible path (unless --no-relay);
   relay decision: parsed failure_class in {egress_blocked,session_start_failed,auth_required} else substring fallback.
   dispatch flags via shlex.join. upload/download_daytona quote(remote_path,safe="/").
8. cmd_simple_ctl/cmd_exec: missing exitCode -> stderr diagnostic + exit 1.
9. Backup: drop .config/opencode/opencode.json from tar list; secrets_included computed by member-name scan
   (key|token|secret|opencode.json|keyring). Restore: verify sha256 vs sibling manifest if present (refuse mismatch);
   staging excludes restore_state heartbeat.json/watchdog.pid (tar filter).
10. jobs passthrough (list/show/log), py passthrough (--code/--timeout), fetch <jid> <remote> <local> (safe jid regex;
    remote must start /home/daytona/jarvis/artifacts/<jid>/; mkdir parents local), stop --session fix (forward to ctl).
11. find_or_create: raise if not started after polls. exec_daytona: one retry on URLError (sleep 2).
    ensure_vault server spawn timeout=15 guarded -> SystemExit diagnostic.
    Relay writeback order: job upload BEFORE alert emit.
Phone scripts:
12. ram-guard.py: whitelist parse "type,pkg,uid" (parts[1]); flock nonblock (locked -> log+exit0); log rotate rename .1 at >1MB;
    relay lease honoured (fresh<21600s + pid alive -> protect com.termux); recheck foreground+protected right before each stop;
    su failures logged in extra_protected; dry-run summary "would_stop="; exit 1 if any STOP-FAILED (non-dry).
13. jarvis-guard.sh v2: flock singleton; probe() via exec pidfile kill -0; check() = heartbeat --check AND probe RUNNING;
    heal: keepalive -> probe -> restart if NOTRUNNING/unknown -> poll check; accurate header/logs.
14. phone-doctor.sh (new): report su id=uid0, shizuku running (pidof/ps), whitelist contains ai.antigem (grep ,ai.antigem,),
    accessibility: setting contains component AND bound (grep "AntiGem Android Automation" in dumpsys accessibility);
    FIX only accessibility setting when missing (append component, enabled=1, re-verify); log ~/jarvis-phone/phone-doctor.log; exit=#unfixed failures.

### C3 (tests/test_autonomy_round3.py + config json ONLY)
Config json: remove default_runtime; add recovery_budget_per_hour: 5.
Tests per autonomy-plan Round3 items: ctl safe_job_id, stop-cancels-running-not-preflight (mocked),
recovery budget exhausted, async resume thread, checkpointless terminal, compile preflight (ensure not called),
wrap future/shebang compile + dict-only extract, jobs list/show/log subprocess, py in-process patched,
ctl_version keys, config validation errors; cloud module loaded with JARVIS_VAULTED=1: unnamed ident=endpoint,
gpu-mismatch skip-reuse, stop fallback no-foreign, may_stop created-only, sync equality (classify samples + wrap output vs ctl);
guard subprocess fake-bin (healthy/dead-daemon-restart/still-dead), ram-guard whitelist pkg,uid + lease unit (import module file, patch su).
All offline; fresh JARVIS_HOME under $HOME per class (pattern from rounds 1-2).

---

## Round 4 — EGM round-2 fix wave (2026-12-12)

Source: ~/projects/.egm/review-loop-jarvis-20261212-round2/goldfish_review_report.md (F01-F18).
- [x] A4 jarvis-ctl  [x] B4 jarvis-cloud + phone guards  [x] C4 test_autonomy_round4.py + config
- [x] Lead docs (README/plan)  [x] Lead merge + all tests (114/114)
- [x] Lead deploy + live verify (via Round-5 restore, 2026-12-12): doctor ok (ctl 2.2.0,
  watchdog pid 8811 after restore setup restart), healthz ready=true, drill --offline ok,
  session stopped/none active. Code tolerates legacy default_runtime (load_config ~L143);
  live config verified free of the key after restore. Backups on disk: pre-r4-20261212,
  pre-r5-20261212, post-r5-20261212 (LATEST). NOTE: an earlier edit here claimed
  egm-r4-fix1/egm-r4-final backups — no such archives exist in backups/ (verified by
  listing 2026-12-13); corrected to actual archives.
- [ ] EGM round-3 verification spot round (codebase+design only, fast) — launched 2026-12-12

### A4 (jarvis-ctl ONLY) — F01,F02,F03,F04,F07,F08,F10,F13(ctl),F14(ctl side),F15,F17(ctl),F18(ctl)
1. Liveness: _pid_is_watchdog unreadable->False except pid==os.getpid() (documented test exception);
   touch_heartbeat stamps pidfile pid only if _pid_is_watchdog; system_health watchdog via _pid_is_watchdog(pidfile or heartbeat pid);
   tick end-touch only on success (finally with ok flag; on exception no end touch).
2. Tick lock: --once acquires same flock nonblocking via _acquire_watchdog_lock; held -> print {"skipped":"tick_already_running"} exit 0.
   Resume registry: global _RESUME_INFLIGHT set; skip duplicates; thread wrapper discards + emit RESUME_FAILED alert on exception.
3. Cooperative cancel: stop cancels running+queued+preflight ALL local incl mode=relay (JOB_CANCELLED + lesson);
   helper _job_cancel_requested(jid) reads job file; dispatch loop checks before each attempt and before recover_colab;
   cancelled -> job status cancelled (preserve, stamps), return {ok:False,cancelled:True,...} without overwrite.
4. Budget choke: recover_colab(force=False): prune epochs; if >=budget and not force -> return {ok:False,error:recovery_budget_exhausted,budget_exhausted:True}
   (+throttled alert via snap); else append epoch+persist BEFORE ensure. Tick missing-branch budget pre-check uses helper, no double-append.
   CLI recover passes force=True. Clamp max_dispatch_retries<=10 in validation.
5. Config: upper clamps (heartbeat<=3600, idle<=86400, exec<=86400, stuck<=604800, retries 1..10, budget 1..1000, watchdog 10..3600);
   retry_backoff_sec validate list of numbers 0..600 len<=10 else default+error; unknown keys (not in DEFAULT_CONFIG) -> _config_errors entries;
   colab_session_name non-empty str else default+error; min_disk_free_gb negative/out-of-[0,100] -> error+default(0.25).
   New keys: max_artifacts_per_job=20, max_artifact_total_mb=200 (validated ints >=1/>=1).
6. Growth: SESSION_LOST hourly throttle via snap last_session_lost_alert_epoch; emit_alert chmod 0600 existing file on open.
   jobs list: summary projection {job_id,status,workload,attempt,failure_class,age_sec,artifacts_count} + --limit (default 50, clamp 1..500) --offset 0;
   jobs log: seek-tail last --max-bytes (default 65536, clamp 1024..1048576) then --lines slice; log_path constrained to LOGS_DIR basename (reject traversal: use LOGS_DIR/f"{jid}.log" canonical, ignore record path except basename check).
7. Wrap: _split_script_prefix consumes leading module docstring (single/multi-line string literal at first code position) then future lines.
   select_runtime unknown workload -> normalize "cpu" (record requested cpu, reason unknown->cpu) matching cloud.
8. Artifacts: accumulate across attempts (union by path); harvest on success AND terminal failure while session alive;
   pre-download size probe: one temp python snippet via run_colab exec printing JSON {path:size} for candidates; skip >50MB pre-download (artifact_errors);
   probe failure -> proceed post-check only. Count cap max_artifacts_per_job + total MB cap enforced across loop (stop harvesting further, error entries).
   Manifest schema unified: {path,label,size,remote_path,stored_path,local_path,storage:"daytona"} (stored==local==daytona path, back-compat local_path kept).
   extract_artifacts returns (artifacts, clean, errors) — malformed JSON lines -> errors [{raw[:200],"malformed_artifact_json"}], stripped from clean. Relay copy must mirror (B4).
9. Stamps: auth-required exit stamps finished (finished_epoch/finished_at; duration None allowed consistent); doctor history:
   add auth_required count bucket, success_rate_terminal=completed/(completed+failed+cancelled), window last20 {n,success_rate,median_duration_sec},
   attempts {mean,max,retry_recovered}, py_invocations from journal count; success_rate legacy kept = completed/total.
10. Lesson surfacing: dispatch terminal failure dicts (fatal/exhausted/ensure-fail) include "lesson_suggestions": suggest_lessons(load_lessons(), error_text, limit=3)
    (best-effort try/except). Doctor suggestions use CLI names ("jarvis-cloud keepalive" / "watchdog --once"), never internal fn names.
11. Exit codes: main start/stop/recover capture payload -> sys.exit(0 if ok else 1); jobs show/log + py parsers accept --json (store_true, ignored);
    snapshot_fresh healthz gate also requires last_status not in {sessions_unreachable,auth_required} (fresh=successfully observed);
    tick unreachable branch preserves observed/unnamed previous values (only set on rc==0).
12. py: --runtime arg (ensure_colab_session(runtime=...)), output JSON includes runtime; journal append state/py-journal.jsonl
    {ts,epoch,code_sha256[:12],rc,duration_sec,runtime} rotate >1MB to .1. Artifact/journal helpers sync-marked for cloud copy where applicable.
13. Cleanups: drop `version` alias (ctl_version only); snapshot defaults add updated_at=None,last_sessions_unreachable_alert_epoch=None,last_session_lost_alert_epoch=None;
    remove unreachable unknown-command branches (lessons/jobs); help= on remaining bare parsers (status/start/stop/recover/health/healthz).
14. _ensure_failure_class: auth markers BEFORE egress bare-hostname markers (401/hostname-in-auth-url -> auth_required). Relay egress superset comment is cloud-side (B4).

### B4 (jarvis-cloud + ~/jarvis-phone/* ONLY) — F03(relay),F04,F05,F06,F09,F11,F12,F13(cloud),F14,F17(relay),F18(cloud)
1. Relay tombstone: progress/final fetch-fresh merge honours status=cancelled (keep cancelled, envelope ok=False error cancelled_by_operator);
   per-attempt progress: fetch fresh remote job, merge progress fields onto it, upload via tmp+rename (upload to <path>.tmp<rand> then exec mv).
   Lease: atomic write (tmp+rename phone-side), refresh per attempt, removal in finally around attempt loop.
   Mismatch-skip orphan: when skipping reuse due hardware mismatch, record relay.orphaned_session + _relay_emit_alert COLAB_ORPHAN_SESSION (best-effort).
2. Relay compile preflight: compile(raw) + compile(wrapped{}) BEFORE _ensure_phone_session; SyntaxError -> failed job writeback
   (status failed, failure_class fatal, no session ensured, stop_result skipped note), return envelope ok=False.
3. Timeout stack: _direct_bound_sec(proxy,sid): best-effort exec cat ~/jarvis/state/config.json parse job_exec_timeout_sec+max_dispatch_retries
   -> bound=attempts*timeout+1200; fallback _job_timeout_sec()*3+300. exec_daytona gains retry=True param; cmd_dispatch direct + keepalive pass retry=False.
   Missing exitCode in cmd_dispatch/cmd_restore -> diagnostic stderr + relay-eligible handling (dispatch) / SystemExit 1 (restore) via _exit_code_or_fail.
   keepalive propagates tick exitCode (missing -> fail).
4. Backup: scan hits -> quarantine rename <archive>.QUARANTINED, do NOT update LATEST, print manifest + SystemExit(1).
   Include ~/jarvis-phone dir in out tar if exists (arcname phone/jarvis-phone). Restore: manifest expected when archive under BACKUPS_DIR:
   missing/corrupt/unparseable manifest -> refuse unless --force-restore (new parser flag). Staging: exclude colab_snapshot.json too;
   rewrite restored running/queued/preflight job jsons to status failed error restored_orphaned (edit extracted files before staging add).
5. Artifacts relay: accumulate+terminal harvest parity (download on success OR terminal failure while session alive);
   count/total caps matching ctl keys (20 / 200MB post-download total check, stop further with errors); unified manifest schema
   {path,label,size,remote_path,stored_path(daytona),local_path(phone tmp legacy),storage:"daytona"}; progress raw key renamed artifacts_raw;
   sanitize basename "_" unified; extract_artifacts 3-tuple mirror (malformed -> artifact_errors).
   ctl downloads use stored_path semantics identical keys.
6. fetch: posixpath.normpath(remote); reject ".." segment; normpath must start with prefix.
7. py cloud: --runtime forward; on direct failure_class in {egress_blocked,session_start_failed} or transport exception (not --no-relay):
   phone one-shot: temp file under HOME, _ensure_phone_session(runtime), _phone_colab_run exec timeout, output JSON {mode:"phone-py",...},
   stop only if created. classify sync comment fixes: RELAY_SYMPTOMS comment "superset of ctl markers (relay fallback only)", dedupe marker line.
8. Flag alignment: lessons add --json forward-if-given; drill --json forward; stop --reason forward-if-given; suggest --query alias (dest for_query);
   jobs show/log --json forward-if-given (ctl accepts no-op after A4#11).
9. Guards: ram-guard enumeration su failures (foreground/pss) -> log ERROR + abort stops exit1 non-dry (dry: log WARN continue);
   resolve/IME su failures log WARN. jarvis-guard: probe cmdline identity (tr '\0' ' ' < /proc/$pid/cmdline | grep -q jarvis-ctl) + kill -0; restart drops --interval (config wins).
   phone-doctor: flock -n singleton (skip-with-log), log rotate .1 at 1MB, setting component exact-member match (split ","), bound check grep component string,
   bound-miss after fix-this-run -> WARN deferred (not failure).
10. Relay lesson surfacing: final envelope best-effort exec ctl lessons suggest --for "<error excerpt>" --json -> envelope["lesson_suggestions"] (try/except).

### C4 (test_autonomy_round4.py + config json ONLY)
Config json: add max_artifacts_per_job=20, max_artifact_total_mb=200.
Tests: ctl tick-lock --once skip (hold lock fd then --once subprocess rc0 skipped json); resume registry dedupe (in-process double tick);
cooperative cancel (dispatch loop recheck: job file cancelled mid-run via mocked run_colab flipping file -> aborted cancelled, recover not called);
budget choke (recover_colab direct calls debit epochs, exhausted refuses, force bypasses); config upper bounds+backoff+unknown-key errors;
SESSION_LOST throttle (two ticks one alert); jobs list limit/projection + log tail cap (seed big log >64KB, assert bounded); 
docstring+future wrap compiles (ctl+cloud); relay compile preflight (cloud module: _run_phone_relay with SyntaxError script, ensure mock NOT called);
fetch .. rejection (pure helper or cmd_fetch patched download); manifest schema keys ctl+relay shapes; malformed artifact -> errors;
auth stamp finished + doctor terminal/windowed history + py journal count; py runtime passthrough (patched ensure capture);
sync equality extended: RUNTIME_FLAGS dicts, session regex behavior sample, _decode_partial samples, extract_artifacts samples, runtime_mismatch samples, indicators (normalize vs select auto).
Guards: ram enumeration-fail abort (patched su), phone-doctor bound-after-fix WARN (fake bin env? if script uses su/dumpsys unmockable, test via PATH fakes for su/dumpsys/settings — write fake bins).
All offline pattern as rounds 1-3.

---

## Round 5 — verified-gap fix wave (2026-12-12, lead audit, evidence-first)

Evidence (lead, 2026-12-12): offline suite 114/114 pass (R1-R4 code landed in repo).
Live `jarvis-cloud doctor`: verdict degraded solely because live host config still
carries legacy `default_runtime` -> unknown-key error (R4 validation) ->
`config_ok=false` -> `healthz` rc=1 ready=false (7/8 checks pass). Live watchdog
pid 8348 = R3 deploy pid: R4 repo code was never deployed, no post-r4 backup
(LATEST = pre-r4), plan R4 boxes unchecked, CTL_VERSION still 2.1.0 (drift invisible).
Doctor bug (ctl ~L2536): "Set never_auto_stop_daytona=true" suggestion keyed to
`config_ok` (now conflates config errors) fires misleadingly while
`profile_config_ok=true`. `deadman_ping_configured=false` live with NO doctor
suggestion (silent gap). Phone guard scripts (`~/jarvis-phone/*`) have no
versioned repo copy; `.gitignore` has no jarvis entries (backups/__pycache__ would
be committed by a careless `git add -A`). README claims 78 tests (stale; now 114+).

- [x] A5 `daytona/bin/jarvis-ctl`  [x] B5 `bin/jarvis-cloud`  [x] C5 `tests/test_autonomy_round5.py` (+ round3 version lines)
- [x] Lead: phone/ copies + .gitignore + docs  [x] Lead merge + full tests (126/126 pass)
- [x] Lead live deploy (2026-12-12): backup pre-r5-20261212 -> restore latest (setup
      restarted watchdog, pid 8348->8811) -> doctor ok ctl 2.2.0 + healthz ready=true
      rc0 + heartbeat --check rc0 + drill --offline ok 6/6 + briefing rc0 -> backup
      post-r5-20261212 (LATEST, secrets_included=false) -> tunnel spot-check
      (colab-safe sessions rc0, none active). Live config verified free of
      default_runtime (absent after restore; exec confirm no-op).
Root-cause correction (lead, verified in code): repo R4 `load_config` (~L143) already
tolerates legacy `default_runtime` silently; the live unknown-key error is R3 code on
the host. Deploying R4+R5 alone therefore restores healthz ready=true. C5 doctor
fixture uses a genuinely unknown key (`bogus_key_xyz`) for the Fix-config-errors
assertion, plus a separate default_runtime-tolerated assertion.

### A5 contract (jarvis-ctl ONLY — no verdict/logic changes beyond these)
1. `CTL_VERSION = "2.2.0"` (marks R4+R5 deploy; drift detectable live vs repo).
2. Doctor suggestions: replace the `if not checks["config_ok"]:` block (misleading
   "Set never_auto_stop_daytona=true..." text) with
   `if cfg.get("never_auto_stop_daytona") is not True:` + same text (accurate cause;
   config-error cause already covered by the `_config_errors` suggestion).
3. Doctor suggestions: add, `if not hb.get("deadman_ping_configured"):` ->
   "Optional dead-man ping is not configured (JARVIS_DEADMAN_PING_URL unset in Agent Vault); heartbeat stays local-only until it is set."
   (substring contract: `dead-man ping is not configured`; advice only, no verdict change.)

### B5 contract (jarvis-cloud ONLY)
1. Pure `summarize_briefing(doctor, healthz, status) -> dict`: defensive (non-dict
   args -> {}, collects `errors` like "doctor payload missing/invalid", never raises).
   Keys exactly: verdict, ready, ctl_version, heartbeat{present,stale,age_sec,
   deadman_ping_configured}, stuck_jobs, failed_jobs, jobs{total,running,completed,
   failed}, recent_alerts (last 3, only ts+kind keys), lessons_count, config_errors,
   suggestions, errors. Precedence: status.heartbeat else doctor.checks.heartbeat;
   status.lessons_summary.count else doctor.checks.lessons.count; status.stuck_jobs
   else doctor.checks.stuck_jobs; doctor.checks.failed_jobs else status jobs_summary.failed;
   doctor.checks.config_errors else [].
2. `cmd_briefing(args)`: `find_or_create_daytona(create_if_missing=False)`, three
   `exec_daytona` calls (`jarvis-ctl doctor --json`, `healthz --json`, `status --json`,
   PATH prefix as in cmd_simple_ctl, timeout 60 each); parse guarded; missing
   exitCode -> payload {} + error entry (do NOT sys.exit mid-aggregation). Print
   short text lines or `--json` dict. `sys.exit(1 if verdict=="critical" or ready is False else 0)`.
3. Parser: `briefing` subcommand with `--json` flag.

### C5 contract (tests/test_autonomy_round5.py + 3 version lines in test_autonomy_round3.py ONLY)
Follow rounds 3-4 isolation/mock patterns; all offline, no network/Daytona/Colab:
1. CTL_VERSION == "2.2.0" in-process.
2. Doctor (subprocess CLI, seeded JARVIS_HOME): config with unknown key
   `default_runtime` + `never_auto_stop_daytona=true` -> suggestions contain
   "Fix config errors" and "dead-man ping is not configured", and do NOT contain
   "Set never_auto_stop_daytona=true". With `JARVIS_DEADMAN_PING_URL=http://127.0.0.1:9/x`
   in env -> dead-man suggestion absent (doctor must not ping).
3. `summarize_briefing`: full fixtures -> every key/value; precedence fallbacks;
   non-dict inputs -> errors populated, no raise; recent_alerts capped at last 3
   with only ts/kind.
4. `cmd_briefing` mocked (patch find_or_create_daytona + exec_daytona by command
   substring): --json prints summary dict; SystemExit 0 when ok, 1 when critical.
5. Update round3 `2.1.0` -> `2.2.0` (3 assertions, only those lines).

---

## Round 6 — capabilities: retention, drift, quota-in-briefing, ARTEX probe (2026-12-13)

Evidence (lead audit 2026-12-13): ctl 2.2.0 live, doctor ok, healthz ready, briefing
works but has NO phone Colab quota (status shows it, briefing doesn't); no repo-vs-live
version drift check (the R4-undeployed failure mode); no job retention on the 3 GB host
(doctor only suggests pruning >500 jobs); jarvis has no ARTEX awareness — ARTEX
`/api/ready` is unauthenticated (server/auth.go bypass list) on 127.0.0.1:8787 and
currently unreachable (graceful-down is the expected live result). Shadow-only rule
for lessons unchanged; prune is operator-invoked, dry-run by default.

- [x] A6 `daytona/bin/jarvis-ctl`  [x] B6 `bin/jarvis-cloud`  [x] C6 `tests/test_autonomy_round6.py`
  (B6/C6 subagents were cancelled mid-flight after landing code+tests on disk; lead
  verified B6 by inspection, ran suite (3 R5 exact-key failures from new quota keys),
  fixed R5 tests minimally (mock quota helper + allow quota/phone_sessions in cmd
  shape), re-ran green.)
- [x] Lead: merge + full tests (153/153 pass)
- [x] Lead deploy (2026-12-13): backup pre-r6-20261212 -> restore latest -> watchdog
  restart (pid 8811->10418; restore alone did not restart daemon this time) -> prune
  dry-run rc0 candidates=[] + version no-drift rc0 + briefing quota line + artex
  probe graceful reachable=false (ARTEX not running) -> backup post-r6-20261212 (LATEST)
- [x] Lead: daily briefing automation (jarvis-morning-briefing, cron 08:00 Asia/Kolkata;
  first run fired late 09:38 IST, output correct, outcome=failed only because briefing
  exit=1 while ready=false) + docs
- [x] FIXED 2026-12-13 (lead): phone colab-relay tunnel down (agent died 00:08Z).
  Root cause: proot glibc DNS returns A-only for daytonaproxy01.eu while phone is
  IPv6-only/NAT64 (no IPv4 route, Errno 101). Fix: NAT64 getaddrinfo shim in
  phone_relay.py (synthesize 64:ff9b::/96 from A records, try first) — versioned
  copy at relay/phone_relay.py, see COLAB-RELAY.md. Verified: agent connected
  04:27:01Z, colab-safe sessions rc=0, doctor ok, healthz ready=true, briefing rc=0
  (morning automation's command passes again).

## Round 7 — remaining-items fix wave (2026-12-13, lead-direct)

- [x] Relay supervision: watchdog was dead (pid 1021, no supervision 00:08->04:19Z
  is why the agent outage lasted hours). New `~/colab-relay/ensure-watchdog.sh`
  (versioned: relay/ensure-watchdog.sh) + `jarvis-relay-watchdog-guard` automation
  every 30m; watchdog restarted pid 12278, idempotent re-run verified. watchdog.sh
  restarts agent if down + refreshes preview at >=20h; boot script pre-exists.
- [x] Opt-in quota brake (cloud): parse_colab_balance + check_quota_guard +
  cmd_dispatch refusal before find_or_create_daytona. JARVIS_MIN_BALANCE_CU unset
  = inert; unparseable balance = fail-open; invalid env = config refusal.
  Live-verified: JARVIS_MIN_BALANCE_CU=5 dispatch -> quota_below_minimum rc=1.
- [x] CTL_VERSION 2.2.0 -> 2.3.0 (R6 features now distinguishable by `version`).
  Deployed: backup pre-r7-20261212 -> restore -> watchdog restart -> version
  no-drift 2.3.0, doctor ok, briefing ok/ready -> backup post-r7-20261212 (LATEST).
  Tests: test_autonomy_round7.py (9) + round3 version lines updated; 162/162 pass.
- [x] Morning-briefing automation proven end-to-end: one-shot smoke automation
  fired on schedule 2026-12-13T04:47:35Z (runs=1, done; deleted after) running
  the same `jarvis-cloud briefing` command, manually verified rc=0. Daily
  08:00 IST run passes whenever ready=true.
- [x] Git: committed locally 44fb4f7 (30 files, secret-scanned staged tree;
  NOT pushed).
- [x] phone-doctor automation failure fixed: shizuku_server died (no shell
  starter exists); doctor now WARNs on missing Shizuku when root passes
  (root supersedes Shizuku here), FAIL only if neither works. Verified rc=0.
- [x] EGM round-3 spot verification: DONE 2026-12-13 (independent reviewer;
  all 7 claims supported; 4 minor defects D1-D4 found and fixed in commit
  d315028: quota non-finite env refusal, probe_artex never-raises, prune
  epoch fallback, doc drift). Deployed same day: backup
  pre-egm-r3fix-20261213 -> restore -> watchdog restart (pid 11037) ->
  doctor ok / healthz ready=true / briefing rc0 / prune dry-run rc0 /
  quota guards verified live (nan invalid rc1, balance 0.0<5 rc1) ->
  backup post-egm-r3fix-20261213 (LATEST). Tests 165/165.
- [x] Colab tier decision (2026-12-13, user): **use free tier** — balance
  stays 0.00 CU, `JARVIS_MIN_BALANCE_CU` stays unset (brake would refuse
  everything at balance 0); reliability comes from checkpoint/resume,
  idle-stop, and the hourly soak. Free-tier sessions remain terminable
  without warning (accepted).
- [ ] Still user-owned: dead-man ping URL (Agent Vault); ARTEX restart
  (blocked: no built binary, no webui dist, no PG binaries in PATH — full
  build+PG setup required; was killed at user request 2026-12-13, not
  rebuilt).

---

## Round 8 — hardening + async dispatch wave (2026-12-13, user-directed "do R8")

Evidence: EGM R3 verification (R7 wave) passed with 4 minor defects, all
fixed/deployed; remaining gaps were the NAT64 shim's zero test coverage,
non-finite values elsewhere in config parsing, synchronous-only dispatch
(blocking agents), unverifiable backups, and no unattended end-to-end proof.

- [x] NAT64 shim tests (`tests/test_autonomy_round8.py`, websocket stubbed)
  + octet-range validation in `_nat64_getaddrinfo` (999.x no longer
  synthesizes garbage).
- [x] Finite sweep: ctl `min_disk_free_gb` NaN/Inf rejected in load_config;
  cloud `parse_colab_balance` handles exponent/negative, overflow -> None.
- [x] `jarvis-cloud dispatch --detach` (background child, quota guard first,
  returns {job_id,pid,log_path}) + `jarvis-cloud wait <job-id>` polling.
- [x] `jarvis-cloud verify-backup [latest|ARCHIVE]`: manifest + SHA256 +
  member secret scan, exit 0 iff ok (shared `_backup_member_secrets`).
- [x] Hourly soak: `jobs/soak.py` (checkpoint+artifact marker) driven by
  `phone/jarvis-soak.sh` (self-throttled hourly, flock singleton); wired
  2026-12-13 as automation `jarvis-soak-hourly`
  (aut_26de8edcb001M6IDiRJUr7v8Ph, every 1h, shell action).
- [x] phone-doctor relay drift check (deployed vs repo sha256, WARN-only).
- [x] Global: shared-context §9 + unified `jarvis-cloud` skill synced to all
  agents (see ~/.config/antigem/AGENT_TOOLS_CONTEXT.md). Plus live-soak
  findings fixed same day (120s session-lost grace + wait failed-confirm).
  Tests 188/188.
- [x] Deployed 2026-12-13 (commits 8cf2c63 + ecc8393): backup
  pre-r8-20261213 -> restore -> watchdog restart -> backup
  pre-r8fix-20261213 -> restore (grace fix) -> watchdog restart (pid 11297
  at restart; tunnel relay agent also restarted with octet-validated shim,
  phone-doctor relay PASS) -> live soak #1 exposed the grace race, soak #2
  via dispatch --detach + wait completed rc0 with checkpoint+artifact
  harvested and fetched to phone -> backup post-r8-20261213 (LATEST,
  verify-backup ok). doctor ok / healthz ready=true throughout.
- [x] Post-deploy permanence (2026-12-13, user-directed): hourly soak
  automation created (above); local commits pushed to fork
  Vishal1234coder/ARTEX branch `jarvis-r8` (= ca9ba2af; origin BaaRai/ARTEX
  push still 403 — viewerPermission pull-only, histories diverged at
  18a44b59, so fork branch not force-push). Still user-gated: external
  dead-man ping URL (needs a healthchecks-style service account; vault env
  verified unset) and Colab paid balance (needs purchase authorization).

### A6 contract (jarvis-ctl ONLY)
1. Pure `select_prunable_jobs(jobs, now_epoch, max_age_sec) -> list`: terminal statuses
   {completed, failed, cancelled} only; age epoch from finished_epoch else
   updated_epoch else parse_iso_epoch(updated_at/finished_at); keep age > max_age_sec
   (strictly); skip unparseable and ids failing `_safe_job_id`; return copies with
   job_id/status/age_sec, oldest first.
2. `prune_jobs(max_age_sec, apply=False) -> {dry_run, candidates:[{job_id,status,age_sec}],
   removed:[ids], errors:[str]}`: candidates from active_jobs()+select_prunable_jobs;
   dry-run touches nothing. Apply: unlink JOBS_DIR/<id>.json and LOGS_DIR/<id>.log
   (missing file ok), per-file OSError appended to errors, continue others; removed
   lists ids fully processed without error.
3. CLI `prune [--days N=30] [--apply] [--json]`: days int-guarded; days<1 ->
   {"ok": false, "error": "days must be >= 1"} exit 1. Else JSON payload from
   prune_jobs(days*86400, apply) exit 0.

### B6 contract (jarvis-cloud ONLY)
1. Briefing quota: in cmd_briefing, call `local_colab_usage_and_sessions()` ONCE
   (try/except -> {"usage": None, "sessions": None}); after summarize_briefing attach
   `summary["quota"] = usage` and `summary["phone_sessions"] = sessions`. Text mode
   gains a Quota line when quota present. Never break briefing on quota failure.
2. Pure `compare_versions(local_version, live_version) -> {local, live, drift, unknown}`:
   drift = both non-empty str and unequal; unknown = either missing/empty. Plus
   `local_ctl_version()` reading REPO_DIR/daytona/bin/jarvis-ctl via regex
   `^CTL_VERSION = "([^"]+)"` (None on failure). `cmd_version`: healthz exec (60s,
   guarded parse, missing exitCode -> live None), print text or --json, exit 1 iff drift.
   Parser `version [--json]`.
3. `probe_artex(base_url=None, timeout=5) -> {url, reachable, http_status, error}`:
   base = arg or env ARTEX_BASE_URL or "http://127.0.0.1:8787" (strip trailing /);
   GET {base}/api/ready via urllib.request.urlopen; HTTPError -> reachable=True,
   http_status=code, error=str(e); URLError/other -> reachable=False, error=str(e);
   never raises. `cmd_artex` [--base-url] [--json]: print, exit 0 iff reachable else 1.
4. Prune passthrough: `cmd_prune(args)` builds ctl_args ["prune"] (+["--days",str] iff
   given, +["--apply"] iff set, +["--json"] iff set) -> cmd_simple_ctl(ctl_args, timeout=60).
   Parser `prune [--days N] [--apply] [--json]`.

### C6 contract (tests/test_autonomy_round6.py ONLY; offline, rounds 3-5 patterns)
1. select_prunable_jobs table: terminal-old kept; terminal-new dropped; running-old
   dropped; boundary age==max dropped (strict >); unparseable skipped; unsafe id
   ("../x") skipped; oldest-first order.
2. prune_jobs seeded JARVIS_HOME: terminal-old job+log, running-old job+log seeded;
   dry-run candidates only, files intact; apply removes terminal files only, running
   intact; terminal job with missing log tolerated.
3. CLI prune subprocess: dry-run rc0 shape {dry_run:true,candidates}; --days 0 rc1.
4. compare_versions table (equal/drift/None/empty); local_ctl_version() == ctl
   CTL_VERSION loaded in-process from repo file.
5. cmd_version mocked exec_daytona: drift -> SystemExit 1; match -> 0.
6. probe_artex with patched cloud-module urllib.request.urlopen: 200 ctx-manager ->
   reachable True status 200; HTTPError(401) -> reachable True status 401; URLError ->
   reachable False; no raise in all.
7. cmd_briefing quota attach: patch local_colab_usage_and_sessions -> quota string in
   --json stdout. cmd_artex: patch probe_artex -> exit codes. cmd_prune: patch
   cmd_simple_ctl, assert forwarded ctl_args.
