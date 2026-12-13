# Daytona–Colab–Jarvis Control Plane Runbook

Lightweight, always-on Jarvis control host on **Daytona** (`jarvis-host`, `1 CPU / 1 GB RAM / 3 GB disk`, EU) dispatching heavy compute, high-RAM, and unrestricted internet workloads to **Google Colab** (`jarvis-colab`), controlled from the phone via **Agent Vault** (`jarvis-cloud`).

---

## 1. Architecture & Command Flow

```
Phone Jarvis / CLI
  └─> jarvis-cloud (Termux, wrapped by `agent-vault run --vault default`)
        └─> Daytona EU (`jarvis-host`, ID 9740bd6f-ab87-4f5e-a78f-a20374ab93f6)
              └─> jarvis-ctl (control plane: preflight, runtime select, state/checkpoints, watchdog, idle guard, alerts)
                    └─> Google Colab (`jarvis-colab`, CPU / High-RAM / T4 GPU)
```

- **Daytona is control-only**: holds `jarvis-ctl`, job state/checkpoints, alerts, watchdog daemon, and lightweight `opencode` free models.
- **Colab executes all heavy work**: ML/GPU, large RAM, media processing, and open internet fetches.
- **Credential boundary (per credential)**: the *Daytona API key* is Agent Vault-only on the phone (placeholders, never on disk). *Colab* OAuth2/ADC credentials are **host-resident on `jarvis-host`** (configured inside the sandbox, never copied from the phone — §10), so `jarvis-cloud exec` (a host shell) must be treated as credential access. Phone credentials (`~/.config/opencode/secrets/*`, `~/.kaggle/access_token`, phone `opencode.json` keys) are never copied to Daytona.

---

## 2. Session Names & Identifiers

| Component | Name | Spec / ID | Notes |
|---|---|---|---|
| Daytona Control Host | `jarvis-host` | `daytona-small` (`1cpu/1GB/3GB`, `eu`, `9740bd6f-ab87-4f5e-a78f-a20374ab93f6`) | Permanent control plane |
| Colab Worker Session | `jarvis-colab` | Dynamic (`CPU` ~13.6 GB RAM / 2 CPU, or `--gpu T4`) | Auto-stopped when idle |
| Phone Entrypoint | `jarvis-cloud` | `~/.local/bin/jarvis-cloud` -> `bin/jarvis-cloud` | Self-wraps via `agent-vault run` |
| Daytona Entrypoint | `jarvis-ctl` | `/home/daytona/jarvis/bin/jarvis-ctl` | Unified cloud control CLI |

---

## 3. Essential Commands (One-Command Operations)

Run from Termux on the phone (never needs raw API keys):

| Action | Command | Behavior |
|---|---|---|
| **One-command Status + Quota** | `jarvis-cloud status` | Auto-starts Daytona if stopped, measures RTT, reports Daytona load, watchdog PID, Colab session & auth status, active/completed jobs, alerts, and Colab compute-unit quota (`colab usage`). Add `--json` for machine output. |
| **Start / Pre-warm Colab** | `jarvis-cloud start --runtime cpu` | Starts/reuses `jarvis-colab` via Daytona and saves `colab_snapshot.json`. |
| **Stop Colab (Save Quota)** | `jarvis-cloud stop [--session NAME]` | Stops **only** the Colab session (never `jarvis-host`) and **cancels running/queued/preflight local jobs** (status `cancelled`, `JOB_CANCELLED`); in-flight ctl dispatch loops honour the cancellation before their next attempt. |
| **Dispatch Workload** | `jarvis-cloud dispatch <script.py> [--workload auto\|cpu\|high-mem\|t4\|l4\|a100\|tpu\|gpu\|ram\|light] [--job-id ID] [--resume] [--no-relay]` | Direct-first (Daytona via tunnel `colab-safe`): uploads job, `jarvis-ctl` preflight-compiles, dispatches, harvests artifacts. On structured egress/start failure it falls back to **phone relay**; `--no-relay` disables. Unknown workloads normalize to `cpu`. Timeouts: Daytona config `job_exec_timeout_sec` (per attempt; rc124 keeps partial stdout/checkpoints) and phone env `JARVIS_JOB_TIMEOUT_SEC` (relay bound; direct wait derived from Daytona config). Fatal-class errors (syntax/import/auth markers) get exactly **one** attempt; terminal failures carry `lesson_suggestions`. Opt-in quota brake: with `JARVIS_MIN_BALANCE_CU` set, dispatch refuses (exit 1, `quota_below_minimum`) before any Daytona call when the parsed Colab balance is below it; unset = inert, unparseable balance = fail-open; invalid or non-finite value (`nan`/`inf`) = config refusal (exit 1, `invalid JARVIS_MIN_BALANCE_CU`). **Free Colab tier is the chosen deployment** (2026-12-13): leave `JARVIS_MIN_BALANCE_CU` unset (balance stays 0.00 CU — the brake would refuse every dispatch); reliability comes from checkpoint/resume, idle-stop, and the hourly soak, accepting that free sessions are terminable without warning. `--detach` spawns a background child dispatch and returns `{job_id,pid,log_path}` immediately; `jarvis-cloud wait <job-id>` polls to a terminal status (exit 0 iff completed). |
| **Keepalive + Watchdog Tick** | `jarvis-cloud keepalive` | Verifies/restarts `jarvis-host` and runs `jarvis-ctl watchdog --once`. |
| **Health Check (APIs/Models)** | `jarvis-cloud health [--live]` | Probes Daytona binaries, APIs, public MCPs, live `opencode` free models, and reports blocked credentials. |
| **Briefing (one-shot summary)** | `jarvis-cloud briefing [--json]` | Aggregates `doctor` + `healthz` + `status` into one summary (verdict, ready, ctl_version, heartbeat incl. `deadman_ping_configured`, stuck/failed jobs, last 3 alerts, lessons count, config errors, suggestions) plus phone Colab quota/sessions. Exit 1 iff verdict `critical` or ready=false. Also runs daily 08:00 Asia/Kolkata via the `jarvis-morning-briefing` automation. |
| **Version drift check** | `jarvis-cloud version [--json]` | Compares repo `CTL_VERSION` with live `healthz` ctl_version; exit 1 iff drift. |
| **ARTEX probe** | `jarvis-cloud artex [--base-url URL] [--json]` | Read-only GET of ARTEX `/api/ready` (default env `ARTEX_BASE_URL` or `http://127.0.0.1:8787`); exit 0 iff reachable. |
| **Prune old jobs** | `jarvis-cloud prune [--days N] [--apply] [--json]` | Forwards to `jarvis-ctl prune`: dry-run by default lists terminal jobs older than N days (default 30); `--apply` deletes their job record + log on Daytona. Running jobs never touched. |
| **Readiness Gate** | `jarvis-cloud healthz` | JSON `{ctl_version, checks, ready}` — 8 checks: state writable, config valid + protected (`never_auto_stop_daytona`), Colab auth, heartbeat fresh, **watchdog daemon alive**, **snapshot fresh** (successfully observed within 3× stale threshold), disk, memory. Exit 0 only when all pass. Run before dispatching real jobs. |
| **Self-Diagnosis** | `jarvis-cloud doctor` | Verdict `ok`/`degraded`/`critical` (exit 1 only on critical) + shadow-only suggestions (auth, disk, stuck jobs, stale heartbeat, dead watchdog, stale/unreachable snapshot, config errors, failed jobs, memory, lessons, job history stats). Never changes anything. |
| **Jobs** | `jarvis-cloud jobs list\|show <id>\|log <id> [--lines N]` | First-class read path for job records/logs on Daytona (status only shows recent counts). |
| **One-shot Python** | `jarvis-cloud py --code "..." [--timeout 300]` | Runs a snippet on Colab via the direct (tunnel) path with no job record/checkpoint wrap; prints `{ok, rc, stdout, stderr}`. |
| **Fetch artifact** | `jarvis-cloud fetch <job-id> <remote> <local>` | Downloads a job artifact from `~/jarvis/artifacts/<job-id>/` on Daytona to a phone path (prefix-enforced). |
| **Heartbeat** | `jarvis-cloud heartbeat [--touch\|--check]` | Watchdog writes `state/heartbeat.json` every tick; `--check` exits 1 when stale (> `heartbeat_stale_sec`, default 180 s). Optional dead-man ping via `JARVIS_DEADMAN_PING_URL` (Agent Vault env; URL never stored or logged). |
| **Lesson Memory (shadow)** | `jarvis-cloud lessons list\|add\|suggest` | Deduped lessons (auto: failures/recoveries/session-lost/stuck; manual: `add --kind K --text T`). `suggest --for "query"` ranks by keyword overlap. Advice only — never auto-applied to dispatch or config. |
| **Recovery Drill** | `jarvis-cloud drill [--offline]` | `--offline` runs pure-logic fixtures (heartbeat staleness, stuck detection, lesson dedup/suggest, missing-session) with zero Colab calls; online adds read-only auth/session probes. Never creates or stops sessions. |
| **Remote Exec** | `jarvis-cloud exec <command...>` | Runs a command on `jarvis-host` via toolbox (vaulted phone CLI), e.g. watchdog restart or `ps` checks. |
| **Alerts Tail** | `jarvis-cloud alerts --tail 20` | Prints recent alert events from `/home/daytona/jarvis/state/alerts.jsonl`. |
| **Verify Backup** | `jarvis-cloud verify-backup [latest\|ARCHIVE]` | Non-destructive check of a backup archive: sibling manifest present/parseable, SHA256 matches, member secret-scan clean. Exit 0 iff ok. |
| **One-Command Backup** | `jarvis-cloud backup [TAG]` | Exports repo + Daytona-live (`jarvis/config,state,bin,artifacts`) + phone guard scripts into `backups/jarvis-backup-<TAG>.tar.gz` + `.manifest.json` (SHA256 + computed secret-scan; scan hit quarantines the archive and never updates `LATEST`). |
| **One-Command Restore** | `jarvis-cloud restore [latest\|ARCHIVE] [--force-restore]` | Verifies SHA256 vs sibling manifest (fail-closed unless `--force-restore`), provisions `jarvis-host` via `setup-daytona.sh`, excludes ephemeral snapshot/heartbeat/pidfile, marks restored in-flight jobs `failed/restored_orphaned`. **Restart the watchdog afterwards** (see §5 recipe) — restore alone does not restart a live daemon. Phone half (tunnel agent `~/colab-relay/`, AntiGem automations) is NOT restored; see §9. |

**Exit codes**: `healthz` 0 iff ready; `doctor` 1 iff `critical` (degraded still 0 — gate on the verdict field, not `$?`); `briefing` 1 iff doctor verdict is `critical` or healthz ready=false; `heartbeat --check` 1 iff stale; `drill` 1 iff any check fails; `dispatch`/`py` propagate job/rc (py = clamped remote rc); `start`/`stop`/`recover` 1 when payload `ok:false`; `jobs show/log` 1 on missing/invalid job; `health` is an informational probe report (always 0 unless it crashes); missing toolbox `exitCode` is treated as failure everywhere. Machine consumers: phone `status --json` wraps the ctl payload under `daytona_jarvis`; ctl `status` without `--json` is text, most other ctl commands always emit JSON; `heartbeat` nests its record at `heartbeat.heartbeat` and carries `ctl_version`.

**Backup scope / phone half**: backups contain the repo, Daytona-live `jarvis/{config,state,bin,artifacts}`, and phone guard scripts (`~/jarvis-phone/`). They do **not** contain the tunnel agent (`~/colab-relay/` — restart via `~/colab-relay/start_phone_relay.sh` + `refresh_preview.sh`, see `COLAB-RELAY.md`), AntiGem automation definitions (recreate: `jarvis-guard-deadman` 5m, `jarvis-phone-ram-guard` 10m, `jarvis-phone-doctor` 30m, `jarvis-weekly-backup` 7d — shell actions running the scripts above), or Colab auth (re-auth inside a fresh host per §10). Weekly backups run automatically via the `jarvis-weekly-backup` automation.

---

## 4. Persistence & Daytona Platform Limits (Honest Guarantee)

Verified API settings on `jarvis-host`:
- `autoStopInterval: 0` (idle auto-stop disabled)
- `autoPauseInterval: 0` (idle auto-pause disabled)
- `autoDeleteInterval: -1` (auto-delete disabled)
- `ttl: null` (wall-clock TTL disabled)
- `autoArchiveInterval: 43200` (30 days — platform maximum returned when `0` is requested; applies only if stopped for 30 consecutive days)

**What Daytona guarantees vs. what it cannot:**
- Daytona will **not** idle-stop or idle-delete `jarvis-host` under normal operation.
- Daytona **cannot** guarantee infinite uptime across platform maintenance, host evictions, or organization quota exhaustion (org memory cap is `10 GiB`; `jarvis-host` uses `1 GiB`).
- **Auto-restart defense**: `jarvis-cloud` checks `jarvis-host` state on every call and automatically issues `POST /sandbox/{id}/start` (or recreates via `jarvis-cloud restore latest`) if Daytona ever stops.

---

## 5. Watchdog, Auto-Recovery, Checkpoints & Idle Quota Guard

### Watchdog & Auto-Recovery
- Runs on Daytona as a **singleton** daemon (`state/watchdog.lock` flock; second daemon exits 1; interval from config `watchdog_interval_sec` unless `--interval` given; PID in `state/watchdog.pid`, logs in `logs/watchdog.log`). Restart recipe after any deploy: `jarvis-cloud exec sh -c 'kill $(cat $HOME/jarvis/state/watchdog.pid); nohup $HOME/jarvis/bin/jarvis-ctl watchdog --daemon >> $HOME/jarvis/logs/watchdog.log 2>&1 &'` (no `--interval` — config wins). `--once` ticks take the same lock non-blockingly (skipped if a tick is already running).
- Saves desired session state to `state/colab_snapshot.json`. `last_status` vocabulary: `unknown`, `auth_required`, `sessions_unreachable`, `not_found`, `stopped`/`stop_rc_<n>`, `recovery_exhausted`, or verbatim Colab status (`IDLE`/`UNKNOWN`/…). `observed_sessions`/`unnamed_sessions`/`sessions_rc` are `null` until a sessions call succeeds.
- Branches per tick: auth-not-ready → snapshot stamp only; sessions API error → `sessions_unreachable` (hourly-throttled alert, **no** recover/resume); named session missing while expected/running → `COLAB_SESSION_LOST` (hourly-throttled) → recovery **budget** (`recovery_budget_per_hour`, default 5, debited inside `recover_colab`; exhausted → `recovery_exhausted`, resumes deferred) → `COLAB_RECOVERED`, and checkpointed jobs resume **asynchronously** (thread per job, in-flight registry); checkpointless running jobs are terminally `failed` (`session_lost_no_checkpoint`), never limbo. Relay-mode jobs are excluded from missing/idle decisions (phone owns them) but not stuck detection.

### Job State Save / Resume
- Each job persists metadata + latest checkpoint JSON at `/home/daytona/jarvis/state/jobs/<job_id>.json` and logs at `/home/daytona/jarvis/logs/<job_id>.log`.
- Dispatched Python scripts automatically receive `jarvis_load_checkpoint(default)` and `jarvis_save_checkpoint(state)` (emitting `JARVIS_CKPT_JSON:...` lines parsed by `jarvis-ctl` after every step).
- On retry/recovery, `jarvis-ctl` pre-seeds `/content/.jarvis_ckpt/<job_id>.json` on the new Colab VM so completed steps are skipped.

### Idle Quota Guard
- Config `/home/daytona/jarvis/state/config.json`: `"colab_idle_stop_sec": 300`, `"never_auto_stop_daytona": true`.
- When no **local** (non-relay) jobs are running, Colab status is `IDLE`, and `now - last_activity_ts >= colab_idle_stop_sec`, `jarvis-ctl` stops **only** the Colab session (`COLAB_IDLE_STOPPED`). Daytona stays running. Unnamed/foreign sessions are observed + alerted, never auto-stopped (leak-safe by design).

### Auto Runtime Selection
- `--workload auto` inspects script imports/tags:
  - `# jarvis:gpu`, `torch.cuda`, `cuda`, `nvidia`, `diffusers`, `whisper`, `cupy` -> `t4` (fallback `["t4", "cpu"]`)
  - `# jarvis:high-mem`, `polars`, `dask`, `pyarrow`, `hyperframes`, `ffmpeg` -> `high-mem` (fallback `["high-mem", "cpu"]`)
  - Default -> `cpu` (`["cpu"]`)
  - Explicit `a100` -> `["a100", "l4", "t4", "cpu"]`; `l4` -> `["l4", "t4", "cpu"]`.
  - Aliases: `light`->`cpu`, `ram`->`high-mem`, `gpu`->`t4`, `tpu`->`["tpu", "cpu"]`; unknown values normalize to `cpu` on both paths. If a reused session's hardware mismatches a GPU-class request (hardware contains `cpu`), the ctl stops it (`runtime_mismatch`) and creates via the fallback chain.

### Autonomy: Heartbeat, Doctor, Lessons & Drills (shadow learning)

Added 2026-12-12 (plan: `autonomy-plan.md`, tests: `tests/test_autonomy*.py` — 188 offline tests across rounds 1–8, no Daytona/Colab needed; EGM review rounds in `~/projects/.egm/review-loop-jarvis-20261212-round{1,2}/`). Round 7 (2026-12-13, deployed live, ctl 2.3.0): opt-in dispatch quota brake (`JARVIS_MIN_BALANCE_CU`), relay watchdog supervision restored + `jarvis-relay-watchdog-guard` automation (30m; watchdog pid 12278). Live verify: version no-drift at 2.3.0, doctor `ok`, quota refusal rc=1 at balance 0.0<5, backup `post-r7-20261212` is LATEST. Round 5 (2026-12-12, deployed live, ctl 2.2.0): doctor suggestions fixed (the `never_auto_stop_daytona` suggestion is now keyed to the actual config value, not conflated `config_ok`; an unconfigured dead-man ping now surfaces as advice), `jarvis-cloud briefing` one-shot aggregator added, phone guard scripts versioned under `phone/` (deployed copies in `~/jarvis-phone/`). Live verify after deploy: doctor `ok`, healthz `ready=true`, backup `post-r5-20261212` is LATEST. Round 6 (2026-12-13, deployed live): `prune` job retention (dry-run default), `version` drift check, briefing phone-quota line, read-only `artex` `/api/ready` probe, daily 08:00 morning-briefing automation. Pre-existing fault found during R6 deploy, fixed same day: phone colab-relay agent died 2026-12-13T00:08Z because proot DNS returns A-only while the phone is IPv6-only/NAT64 (Errno 101); agent now installs a NAT64 getaddrinfo shim (`relay/phone_relay.py`, see `COLAB-RELAY.md`) — tunnel verified restored (sessions rc=0, doctor `ok`, healthz `ready=true`, briefing rc=0). Round 8 (2026-12-13): NAT64 shim tests + octet-range validation, finite-value sweep (ctl `min_disk_free_gb`, cloud balance exponent/overflow), `dispatch --detach` + `wait`, `verify-backup`, hourly soak (`jobs/soak.py` + `phone/jarvis-soak.sh`, self-throttled), phone-doctor relay-drift check; Jarvis also made permanent/global for all agents (shared-context §9 + unified `jarvis-cloud` skill, synced):

- **Heartbeat / dead-man's switch**: the daemon tick touches `state/heartbeat.json` at start and on success at end, stamped with `source` (`watchdog` daemon / `once` / `manual`) and the pidfile daemon pid — one-off touches can never fake daemon liveness (`_watchdog_alive` identity-checks `/proc/<pid>/cmdline`). `jarvis-cloud heartbeat --check` exits 1 when age exceeds `heartbeat_stale_sec` (default 180 s). If `JARVIS_DEADMAN_PING_URL` is set in the Daytona environment (via Agent Vault, never on disk), each touch also GETs it; only `ping_ok`/`ping_http` are recorded. `snapshot_fresh` (healthz) means a tick **successfully observed** sessions/auth recently — auth-required/unreachable ticks do not count as fresh.
- **Self-diagnosis**: `jarvis-cloud doctor` returns verdict `critical` (auth missing, disk at/below `min_disk_free_gb` default 0.25 GB, stuck jobs > 0, or present-but-stale heartbeat), `degraded` (heartbeat absent, dead watchdog, stale/unreachable snapshot, config errors, unwritable state, unprotected config, low memory ≤256 MB avail, bad profile config), else `ok` — plus suggestions and `checks.history` (terminal-denominator success rate, last-20 window, median duration, top failure classes, `py` invocations). `healthz` is the stricter binary gate (all 8 checks must pass). Both are read-only.
- **Stuck-job detection**: jobs in `running/queued/preflight` untouched for > `stuck_job_sec` (default 3600 s) are flagged in `doctor`/`status`, and the watchdog emits a throttled (hourly per job) `JOB_STUCK` alert + lesson.
- **Lesson memory (shadow mode)**: failures, recoveries, session loss and stuck jobs auto-record deduped lessons in `state/lessons.jsonl` (0600; dedup by normalized kind+text with a `count`); manual lessons via `lessons add`. `lessons suggest --for "..."` surfaces relevant past lessons before a retry. **Lessons and doctor suggestions are advice only — they never change dispatch, runtime selection or config.** Applying a lesson stays an explicit operator decision.
- **Drills**: `jarvis-cloud drill --offline` exercises the pure decision logic (staleness, stuck detection, dedup, suggesting, missing-session) with synthetic fixtures and makes zero Colab calls; online mode adds read-only auth/session probes. Drills never create/stop sessions.

---

## 6. Alerts Path

- Structured JSONL alerts are appended on Daytona at `/home/daytona/jarvis/state/alerts.jsonl` (0600, rotated at 5 MB to `alerts.jsonl.1`) for: `COLAB_STARTED`, `COLAB_START_FAILED`, `COLAB_STOPPED`, `COLAB_IDLE_STOPPED`, `COLAB_SESSION_LOST`, `COLAB_SESSIONS_UNREACHABLE`, `COLAB_RECOVERING`, `COLAB_RECOVERED`, `RECOVERY_BUDGET_EXHAUSTED`, `JOB_CHECKPOINT` (checkpoint **keys** only, never payloads), `COLAB_RETRY`, `JOB_DONE`, `JOB_FAILED`, `JOB_STUCK`, `JOB_CANCELLED`, `AUTH_REQUIRED`, `WATCHDOG_ERROR`.
- Surfaced directly to the phone via `jarvis-cloud status` and `jarvis-cloud alerts`.
- Optional outbound webhook forwarding via `JARVIS_ALERT_WEBHOOK_URL` environment variable (populated via Agent Vault, never stored on disk).

---

## 7. APIs, AI Models, MCPs & `hf-*` Inventory on Daytona

- **Working natively on Daytona**:
  - `opencode` (`1.19.4`) verified-free models (`~/.local/share/hf/model-routing.json`): `opencode/mimo-v2.6-flash-free` (`~8.4s` measured), `opencode/deepseek-v4.1-flash-free` (`~5.6s` measured), `opencode/muse-ember-1.1-free`, `opencode/subq-savant-1.4-free`, `opencode/hy4-flash-free`, `opencode/nemotron-3.5-super-vl-free`.
  - Public endpoints reachable from Daytona Tier-1: `api.opencode.ai` (200), `openrouter.ai` (200), `api.github.com` (200), `mcp.figma.com/mcp` (405), `colaboratory.googleapis.com` (404), `colab.pa.googleapis.com` (404), `oauth2.googleapis.com` (404).
  - Lightweight tools installed on Daytona: `google-colab-cli` (`0.8.1`), `agent-vault` (`0.40.2`), `jarvis-ctl`, `colab-safe` (relay proxy + `COLAB_CLI_PUBLIC_API=0`, see `COLAB-RELAY.md`), `hf-research`.
- **Blocked / Not Migrated (Agent Vault placeholders only — zero plaintext keys on disk)**:
  1. **Colab inside Daytona — direct (primary)**: auth is configured **inside** `jarvis-host` (never copied from the phone — see §10). Raw Daytona egress still resets `colab.research.google.com`/`*.colab.googleusercontent.com` (Errno 104), but the tunnel relay in `COLAB-RELAY.md` (phone-initiated WebSocket to the sandbox preview edge + CONNECT proxy on `127.0.0.1:18081` + tunnel-aware `colab-safe` wrapper; phone agent in `~/colab-relay/`, daemon in `~/.colab-relay/`) makes `colab new/exec/upload/download/stop` work **from Daytona itself** when the phone agent is online (verified exec + file round-trip 2026-12-12). `jarvis-ctl` dispatch uses this direct path first. **Phone-execution relay fallback** (§10): if direct fails with egress/start symptoms, `jarvis-cloud` executes via the phone `colab` CLI instead (correlated failure domain: both need the phone online — expected, documented). Credential boundary: the *Daytona API key* is vault-only on the phone; Colab OAuth2/ADC credentials are **host-resident on `jarvis-host`** (reauth there, never copied from phone), so `jarvis-cloud exec` (host shell) must be treated as credential access.
  2. **`bansos`, `malibu`, `openrouter`**: configured with `{env:...}` placeholders; blocked needing Daytona Agent Vault entries (plus `bansos.gratis` and `api.malibu.tech` hit Daytona Tier-1 egress reset).
  3. **`xkiro`**: blocked needing Daytona vault entry + Daytona egress reset + upstream `api.xkiro.com` HTTP 521 on chat completions.
  4. **`tokenrouter` (`127.0.0.1:8788`), `fortytwo` (`127.0.0.1:8789`)**: phone-localhost proxies; unreachable from Daytona cloud without a tunnel.
  5. **`kaggle` (`KAGGLE_API_TOKEN`)**: placeholder `~/.kaggle/access_token`; needs Daytona vault entry for direct Daytona use.
  6. **Phone-local MCPs** (`android_automation_mcp`, `browser_mcp`, `jarvis_mcp`, `network_mcp`, `terminal_mcp`, `notes_mcp`, `theme_mcp`, `pet_mcp`, `language_mcp`, `mini_app_developer_mcp`, `custom_plugin_developer_mcp`, `rea`, `google_flow_mcp`, `extension_*`): disabled on Daytona (`127.0.0.1:8767/8867` are phone-only); `context7` (`mcp.context7.com`) is egress-reset on Daytona Tier-1; `figma` (`mcp.figma.com`) is reachable.

---

## 8. Latency & Quota Tradeoff

Measured baselines:
- **Phone -> Daytona**: cold `GET /sandbox/{id}` `3329 ms`, warm `473.5–491.4 ms`; toolbox exec `238.2 ms` min / `337.5 ms` avg / `430.5 ms` max (vs. `~37 s` with legacy `hf-cloud` wrapper).
- **Colab**: `colab new` (CPU) `13.55 s`; warm `colab exec` `9.84–11.25 s`; `T4` GPU allocation verified available (`gpu-t4-s-ft-...`).
- **Tradeoff**: Keeping `jarvis-host` permanently warm saves cold VM boot while costing 0 Colab units. Keeping `jarvis-colab` warm saves `~13.5 s` per job at `0.08 compute units/hr` (CPU); `colab_idle_stop_sec=300` bounds idle burn to 5 minutes after the last job finishes.

---

## 9. Cleanup

- Stop Colab worker only (keeps Daytona permanent): `jarvis-cloud stop`
- Manual emergency Colab stop from phone: `colab stop -s jarvis-colab` (for an unnamed/foreign relay session use its endpoint id from `colab sessions`: `colab stop -s <endpoint>`)
- Note: **Never** stop or delete `jarvis-host` under normal idle cleanup.

---

## 10. Proper Colab Setup on Daytona & Phone-Relay Dispatch

### Always `colab-safe` on Daytona (never raw `colab` in SSH)

```bash
# Inside jarvis-host (~/.bashrc and ~/.zshrc, persisted idempotently by setup-daytona.sh):
export PYTHON_KEYRING_BACKEND=colab_file_keyring.LocalFileKeyring
export COLAB_CLI_PUBLIC_API=0
export GOOGLE_APPLICATION_CREDENTIALS="$HOME/.config/gcloud/application_default_credentials.json"
alias colab="$HOME/.local/bin/colab-safe"
```

- Raw `colab` in an interactive SSH shell bypasses the file-keyring backend (`colab-safe` sets `PYTHON_KEYRING_BACKEND=colab_file_keyring.LocalFileKeyring`); that caused the Forbidden/keyring warnings in the user log. Always run `colab-safe ...` (or rely on the alias above).
- `setup-daytona.sh` ensures all four lines in **both** `~/.bashrc` and `~/.zshrc` with `grep -Fxq` before appending, so re-runs/restores are idempotent.

### Auth state on Daytona (verified live)

- `colab-safe whoami` inside `jarvis-host`: **OK** — provider `adc`, the authorized Google account, scopes including `colaboratory` / `cloud-platform` / `drive.file`, token with ~59 min expiry and a refresh token present.
- Auth files present on Daytona: `~/.config/colab-cli/keyring.enc` + `~/.config/colab-cli/.keyring.key` (ops file-keyring backend) and `~/.config/gcloud/application_default_credentials.json`. Values are never printed or copied between phone and Daytona; placeholders only in backups.
- `colab-safe test-public-api`: **Public API (`colaboratory.googleapis.com`) OK; Tunnel API (`colab.research.google.com`) FAILED.**

### Why direct Daytona->Colab is blocked (evidence)

- `google-colab-cli` 0.8.1: `colab new` **always** assigns via the tunnel host (`https://colab.research.google.com/tun/m/assign`) regardless of `COLAB_CLI_PUBLIC_API=1`; the public API is list-only (`GET /v1beta/runtimes`). `colab exec` into an existing runtime also resets through the runtime proxy host.
- Both fail at the Daytona Tier-1 egress TLS proxy with `ConnectionResetError` Errno 104 (transparent SNI filtering; no proxy env vars inside the sandbox). Live failures: job `job-1797080727` → `COLAB_START_FAILED`; a fresh `colab new -s sweet` from Daytona failed identically.
- **Status update (2026-12-12 evening, supersedes the two bullets above)**: tunnel relay makes direct Daytona→Colab work via the tunnel `colab-safe` wrapper (forces `COLAB_CLI_PUBLIC_API=0`, proxy env, ADC injection — the profile line below is legacy; the wrapper overrides it at exec time). Direct is primary; phone relay below is the fallback when direct fails on egress/start symptoms. Auth already works on Daytona — do not copy raw keyring files from the phone.

### Phone-relay dispatch (fallback when direct fails)

```
jarvis-cloud dispatch <script.py> [--workload cpu|high-mem|t4|gpu] [--no-relay]
  1. Direct-first (unchanged): upload script to Daytona, `jarvis-ctl dispatch`.
     Success → done, mode "direct".
  2. On egress/auth-start failure (Errno 104 / connection reset / COLAB_START_FAILED / tunnel):
     phone relay — Daytona stays control plane, the phone's colab CLI executes.
  3. Write-back: log + job JSON (status/checkpoint/stdout_tail, mode "relay") uploaded to
     ~/jarvis/logs/<job_id>.log and ~/jarvis/state/jobs/<job_id>.json on Daytona,
     plus a JOB_DONE/JOB_FAILED alert via jarvis-ctl emit_alert.
```

- Checkpoint semantics are identical to direct mode: the relay uses the same `wrap_script_with_checkpoint()` / `extract_checkpoints()` logic as `jarvis-ctl` (copied into `bin/jarvis-cloud`), seeded from the prior remote job JSON (`~/jarvis/state/jobs/<job_id>.json` fetched over the Daytona toolbox).
- Phone session handling (ownership = **created by this relay call**, never name-equality): reuse `jarvis-colab` or the single existing listed session (unnamed sessions are addressed by endpoint id) unless its hardware mismatches a GPU-class request, else `colab new -s jarvis-colab` with flags mirroring `jarvis-ctl`. Up to 3 attempts with backoff; a failed attempt stops+recreates **only if this relay created the session** — pre-existing/foreign sessions are re-ensured (not recreated) and **left running** afterwards (`relay.stop = {ok:true, skipped:true, note:"pre-existing foreign session left running"}` — check this field; quota keeps burning on foreign sessions by design). Fatal-class errors break immediately without recreating. Mid-run, the relay claims a Daytona job record (`mode:"relay"`, progress per attempt, lease file `~/jarvis-phone/relay-lease.json` honoured by the phone RAM guard) and honours operator `cancelled` tombstones.
- **Quota**: sessions this relay created are stopped after the job (target ident only — never other sessions); foreign sessions are left running (see above) and must be stopped manually by endpoint (`colab stop -s <endpoint>`, list via `colab sessions`). Verify with `jarvis-cloud status` (watchdog, jobs, phone `colab usage`).
- `--no-relay` opts out: a direct egress failure then just exits non-zero with the `jarvis-ctl` result.
- Wrapped relay scripts are written under `$HOME` on the phone: the phone `colab` wrapper binds `$HOME` into its container at the same path, but not `$TMPDIR`, so a `$TMPDIR` script path is invisible to `colab exec -f`.
