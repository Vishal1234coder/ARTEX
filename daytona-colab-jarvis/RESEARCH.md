# Daytona (control) → Colab (heavy work) Jarvis — automation research & prioritised roadmap

**Status:** research only. Nothing in Daytona, Colab, configs, or running setup was changed.
**Date:** 2026-12-12 · **Scope:** phone Jarvis (command) → permanent lightweight Jarvis control runtime on Daytona (protected from auto-stop/self-kill; core tools + configured local AntiGem APIs + AI models via Agent Vault placeholders) → all heavy/RAM/internet/long work on Google Colab operated from Daytona.
**Already in the plan (assumed, not re-litigated here):** empty Daytona first; Colab auto-recreate with saved config/state; watchdog health-check; job state save/resume; idle Colab auto-stop for quota; auto runtime selection; phone alerts; one-command status/quota; one-command backup/restore; low latency.
**This document:** what *else* makes that fully automated, reliable, and as error-free as possible — plus honest platform limits. Every load-bearing capability claim below is tied to an official source or a live local check; unverified items are flagged, never asserted.

> Method / honesty note: `websearch` failed here (HTTP 402/429, known on this device) and Context7 was unavailable (connection refused) on 2026-12-12, so facts were verified by direct fetch of official docs (Daytona v0 docs at daytona.io, Daytona v2 docs at daytona.com, Google Colab FAQ/ToS, google-colab-cli README/docs on GitHub, Google SRE Book) and by read-only local CLI checks (`daytona sandbox list/info`, `colab sessions/usage/status`, `hf-cloud --help`). Prices/limits that fluctuate are marked as such.

---

## 0. Verified current state on this device (read-only, 2026-12-12)

| Item | Verified fact | Why it matters |
|---|---|---|
| Daytona sandbox `jarvis-host` | Exists, `started`, region `eu`, `daytona-small` (1 vCPU / 1 GiB / 3 GiB), `autoStopInterval=0`, `autoPauseInterval=0`, `autoDeleteInterval=-1`, `autoArchiveInterval=43200` (30 days), `ttl` unset | Already matches the *protected* profile for v0 (see §1). Do not let generic render tooling recreate it with different values. |
| Colab session `jarvis-colab` | Exists, CPU / Standard, `IDLE`, last exec 2026-12-12 07:30 UTC; `colab usage`: balance **0.00 CU**, rate 0.08 CU/hr, 1 active assignment | Zero balance = free-tier restrictions apply (see §2 ToS warning). Rate is a live observation, not a guaranteed price. |
| `hf-cloud` render sandboxes | Created with `autoStopInterval=30`, `autoDeleteInterval=-1` (`~/.local/bin/hf-cloud` line 188), snapshot default `daytona-large` | Correct for ephemeral renders, **wrong for a permanent control host**. The control sandbox must never reuse this ensure-sandbox logic. |
| Secrets pattern | Daytona key already migrated to Agent Vault (`daytona-api`/`daytona-toolbox` services); on-disk copies are placeholders; vault substitution + host deny verified (`~/projects/agent-vault-migration.md`) | The Daytona-side Jarvis should follow the same placeholder pattern; Daytona's own Secrets feature is the sandbox-internal equivalent (§7). |
| Local tools available to the control runtime's templates | `daytona` CLI (`daytona-v0`), `colab` CLI 0.8.1 (`new/exec/run/sessions/status/usage/stop/install/upload/download/log`), `hf-cloud` | All Colab orchestration the roadmap needs already exists in CLI form; nothing exotic must be invented. |

---

## 1. Daytona anti-auto-stop / keep-alive — options and limits

### ⚠️ First decision: Daytona now has TWO platforms

- **v0** (`daytona.io/docs`, v2.10): container sandboxes + VM/Windows/GPU classes, API `https://app.daytona.io/api/sandbox`, CLI `daytona-v0`, snapshots `daytona-small/medium/large`. **This is what `hf-cloud` and `jarvis-host` use today**, and the only one documented to run truly indefinitely in one setting.
- **v2** (`daytona.com/docs`, v2.11): VM-only (Firecracker/QEMU), API `https://api.daytona.com/sandboxes`, CLI `daytona sandbox …`. Its lifecycle timeouts include a **lifetime cap (max 86400 s = 24 h unless the org/plan raises it)** with no documented per-sandbox DISABLED value. "Permanent" on v2 therefore means an *external watchdog* re-anchoring the timeout (`update_lifecycle_policy(timeout_seconds=86400)`, documented "re-anchor" pattern) or pause-on-timeout + wake-on-request — more moving parts.
- v0→v2 migration exists but is lossy (only archived containers importable one-by-one; volumes, preview URLs, memory state, auto-archive/auto-delete and v0 secret env vars not carried). GitHub `daytonaio/daytona` README states the repo is unmaintained as of June 2026 — do not build against it.

**Roadmap call:** build the permanent control host on **v0 now** (matches existing tooling, one-setting indefinite run), and treat v2 as a tracked migration risk (P2-1), not the foundation. Flagged as a decision for the lead/owner, not silently assumed. Sources: https://www.daytona.io/docs/en/sandboxes/ · https://www.daytona.com/docs/lifecycle.md · https://www.daytona.com/docs/migrate-from-v0.md

### v0 keep-alive facts (verified)

- Default auto-stop = **15 min inactivity, and it fires even while internal processes run.** A busy-loop/keep-busy script does **not** reset the timer — only lifecycle updates, preview network requests, active SSH, Toolbox SDK calls, or explicit `refresh_activity()` / `POST /api/sandbox/{id}/last-activity` do. *Anti-pattern to ban: "sleep-loop heartbeat" scripts as a keep-alive strategy.*
- **`autoStopInterval=0` officially disables auto-stop** ("Running indefinitely" section). Auto-pause (VM-only, default 60 min, mutually exclusive with auto-stop) = `0` disables.
- **`ttlMinutes` (wall-clock TTL) is separate:** destroys the sandbox in *any* state at a hard deadline; `0`/unset = no TTL. Auto-stop=0 does **not** disable a set TTL — leave it unset/0 for the control host.
- `autoDeleteInterval`: `-1` disables, `0` = delete immediately on stop. Ephemeral/GPU sandboxes are auto-deleted on stop — never use those classes for the control host.
- Auto-archive (containers, fires only while stopped): unset default 7 days, `0` = maximum 30 days; **no documented "disable" value** — a stopped control sandbox eventually archives (filesystem → object storage; `start()` restores; recoverable, not deletion). `jarvis-host` currently has 30 days — acceptable grace, but the watchdog must restart it long before that.
- Billing by state (v0): started = vCPU+RAM+disk; stopped/paused = disk only; archived = free. Snapshots remain billed for storage. Pricing (daytona.io/pricing, per-second): vCPU $0.0504/h, RAM $0.0162/GiB/h, storage $0.000108/GiB/h after first 5 GiB free. **Calc: small 1/1 always-on ≈ $0.0666/h ≈ $48/30 days** (the advertised $200 free credit ≈ 125 days at this size). A `large` (4/8) host would be ~$242/30 days — sizing discipline matters (§9).
- Org tiers (v0 Limits page; note the page is internally inconsistent for Tier-1 RAM — 10 GiB in one table, 20 GiB in another; verify in dashboard): T1 email-verified 10 vCPU / 30 GiB storage; T2 $25 top-up 100 vCPU/200 GiB/300 GiB; T3 $500; T4 $2000/30d. Creation rate limit 300–600/min is generous. Regions on shared v0: `us`/`eu` only (+ dedicated/BYOC custom via sales).
- Egress: Tier 1/2 network restrictions **cannot be overridden per-sandbox** (org restrictions win; "essential services remain reachable", list unspecified); Tier 3/4 get full internet + strict allowlists. **Must be tested from the empty sandbox first** (§6 preflight): can the control host reach Colab's endpoints and the phone's control channel on the current tier?
- No native cron/scheduled actions, health checks, or restart policies were found in either v0 or v2 docs (absence in docs ≠ proof of absence in an undisclosed dashboard feature — plan as if none exists). A resting sandbox "never runs again on its own" (v2 lifecycle wording; same practical truth on v0): **restart supervision must be built** (§3).

### Protected control-sandbox profile (v0, recommended)

Container, `daytona-small`, non-ephemeral, `autoStopInterval=0`, `autoPauseInterval=0`, `ttl` unset/0, `autoDeleteInterval=-1`, `autoArchiveInterval=0` (30-day grace), distinct name/labels (never share the `hf-cloud` render sandbox), signed preview URLs only, wallet auto-top-up set. **Verify by GET after creation** that all intervals read back exactly as intended — one API call, catches dashboard/default drift. `jarvis-host` already matches this profile; the roadmap item is to *pin and assert* it, not recreate it.

**Cheaper alternative to price honestly:** let the host pause/stop when idle and wake on demand (v0: stop→start preserves filesystem; v2: `wake_on_request`). Always-on small ≈ $48/mo buys instant availability; pause-when-idle trades first-command latency (boot/wake) for ~disk-only cost. Decide by measured wake latency in the empty-first tests, not by guess.

---

## 2. Colab session expiry and auto-recreate via `colab` CLI

### Hard limits (official, verified)

- **Max runtime 12 h generally; 24 h continuous only on Colab Pro+** with sufficient compute units (CU). Paid runtime ends at backend termination when CU are exhausted; exhausted paid users revert to free-tier policies. Resources are explicitly **not guaranteed/unlimited** on any managed tier.
- **Idle timeout minutes are not published** ("vary over time; Colab does not publish these limits"). Do not hardcode an idle number anywhere — measure and adapt (§3).
- CU grants (signup-page source): Pro 100 CU/month, Pro+ 600 CU/month (total), PAYG packs 100/500 CU; CU expire after 90 days. **No official public per-hour rate table** — the authoritative live signal is `colab usage` (balance + aggregate CU/hr + active assignments). Local live observation 2026-12-12: CPU session rate shown as 0.08 CU/hr with balance 0.00 — observe, don't budget from this single number.
- CLI accelerators: GPU `T4/L4/G4/H100/A100`, TPU `v5e1/v6e1`; `--high-mem` only for CPU/T4/A100 shapes and requires Pro/Pro+ entitlement. RAM/disk GB quotas are not published in the FAQ (free = standard profile; paid = high-memory subject to availability + CU balance).
- CLI execution: `colab exec --timeout` (default 30 s) is an **idle-silence** limit, not total runtime — long silent compile/download phases need `--timeout 0`. `colab run` = allocate→execute→-teardown (even on exception) — the natural fire-and-forget heavy-job primitive; `--keep` retains the VM.
- Liveness: the old keep-alive ping was removed upstream (2026-09-25); backend maintains liveness from kernel activity. There is **no supported way to hold a VM alive indefinitely**, and `nohup` background servers are undocumented and collide with idle reclamation. Treat Colab as *rentable bursts*, never as a permanent host. Runtime proxy tokens expire after 1 h; the CLI refreshes them, but long-lived `repl`/`ssh` connections are not refreshed mid-session — long sessions may need reconnect. If the endpoint is no longer assigned, local state is pruned: the correct response is *recreate*, not reconnect.
- Allocation retries on network errors (default 3 retries, backoff 10/20/40 s, env-tunable `COLAB_CLI_ASSIGN_RETRIES` etc.); HTTP 412 `TooManyAssignmentsError` is **not** retried — the supervisor must handle it (§3).
- Drive persistence: `/content` VM-local disk dies with the VM. `colab drivemount` requires an interactive OAuth consent (600 s window; approving account must match `colab whoami`) — **the first mount on a fresh VM cannot be fully unattended**. Drive also has ~10k-items-per-folder failure mode and per-user op/bandwidth quotas. Pre-seeding state via `colab upload` from Daytona avoids the interactive step.

### ⚠️ ToS tension — must be faced honestly

From the official FAQ: on **all** managed runtimes, file hosting/web-service offerings, torrents, remote proxies, crypto mining, DDoS, password cracking, multi-account circumvention, deepfakes, and containerization-to-circumvent are disallowed. Additionally, on **free / zero-CU-balance runtimes** (terminable at any time without warning): *remote control such as SSH shells/remote desktops*, bypassing the notebook UI via a web UI, chess training, distributed-computing workers. Paid plans with a positive CU balance remove those additional restrictions.

Meanwhile the *official* CLI deliberately supports headless automation and `colab ssh`. The consistent reading (flagged as interpretation, decision for owner): **operate Colab only under your own single paid account with a positive CU balance** (Pro+ also buys the 24 h background-execution guarantee), never multi-account, never account-sharing, and keep heavy jobs as foreground kernel execution under `exec`/`run` with checkpointing — not as detached `nohup` servers. Budget check belongs in §9. Sources: https://research.google.com/colaboratory/faq.html · https://research.google.com/colaboratory/tos_v6.html · https://raw.githubusercontent.com/googlecolab/google-colab-cli/main/README.md (+ docs/01–05)

### Auto-recreate recipe (applied to this setup)

1. Supervisor (on Daytona) polls `colab sessions` (syncs/prunes local state) + `colab usage` (quota brake).
2. Missing/pruned session → `colab new -s <name> [--gpu …] [--high-mem]` → `colab install -r requirements.txt` → restore checkpoint (Drive mount if already consented on that VM class, else `colab upload` seed from Daytona volume) → resume (§4).
3. Fire-and-forget heavy jobs prefer `colab run script.py` (self-cleaning); persistent sessions only when reusing a warm VM pays off.
4. Auth: `--auth adc` is the practical headless path (scopes: `openid, cloud-platform, userinfo.email, colaboratory`; missing scopes → 401). Persist ADC file + `GOOGLE_APPLICATION_CREDENTIALS` on the Daytona volume; verify with `colab whoami`. OAuth2 copy-paste flow needs a browser+keyring per run — wrong tool for unattended control. First-use accounts may also need a one-time browser ToS acceptance before allocation works.

---

## 3. Watchdog / self-healing / retry / backoff design

*(Expanded pattern catalogue folded in from dedicated watchdog research at the end of drafting; core applied design below.)*

### Three-layer supervision (applied)

1. **In-sandbox process supervisor (Daytona control host).** The control service runs under a supervisor (systemd if the snapshot provides it, else supervisord/pm2-style loop, else a dumb `while`+restart wrapper with log capture). It restarts the *service*, never the *sandbox*. Keep it boring and dependency-free — if the supervisor needs the network, it is not a supervisor. Verified supervisor semantics to copy: systemd `Restart=` + `RestartSteps=` (3–5 exponential steps from `RestartSec=` to `RestartMaxDelaySec=`) [systemd.service man]; PM2 exponential-backoff restart + `max_memory_restart` (prevents crash-looping against a down dependency by backing off instead of spinning); supervisord as PID-1-friendly fork/exec monitor whose subprocesses don't daemonize, so signals propagate. A restart must re-attach to checkpoint state (§4), not start from zero, and the service must handle SIGTERM by flushing its checkpoint before exit (12-factor Disposability: processes "can be started or stopped at a moment's notice" with graceful shutdown).
2. **Daytona-side job supervisor (Colab orchestration).** A single supervisor process owns all `colab` CLI calls (one writer to `sessions.json` state — see §6). It polls `colab sessions`/`status`/`usage`, recreates pruned sessions (§2), enforces the idle auto-stop policy itself (the CLI has **no** idle auto-stop: last-exec timestamp → `colab stop`), and is the quota brake (§9).
3. **Phone-side dead-man's switch.** The phone periodically health-checks the control host (signed preview URL GET / Daytona API GET — cheap, no sandbox wake needed on v0). Missed beats → alert the user + attempt `daytona sandbox start`. This layer exists because layers 1–2 cannot report their own death. Design it as a true dead-man's switch (healthchecks.io model: alert when a ping is *missing* beyond `period + grace`, with logs attachable to each check): every job chunk and every supervisor tick pings; the checker alerts/resumes when `now − last_ping > period + grace`. This catches hung-but-alive workers that process-alive checks miss. Route alerts over **two independent notification channels** (healthchecks.io recommendation — one transport failure must not silence the alert; implement Telegram/Discord as your own webhook fan-out adapter, don't assume a first-party integration). Daytona webhooks (`sandbox.created`, `sandbox.state.updated`, snapshot/volume events; v2 also low-balance, Svix-signed, retried-until-ack ⇒ **receiver must be idempotent**) are the push complement to polling — docs recommend webhooks over polling.

**Three probes, don't conflate them** (Kubernetes model): *startup* = preflight passed (deps installed, volume mounted, secrets resolve as placeholders, §6/§7); *readiness* = accept new chunks (not saturated, Colab quota OK); *liveness* = checkpoint sequence is **advancing**, not merely CPU-busy. Restart only on liveness failure; shed/defer load on readiness failure. Liveness-by-progress is what makes a wedged-but-looping Colab job detectable.

### Retry policy (applied to Colab + Daytona calls)

- **Timeouts first, then bounded retries with full jitter, error-class aware.** AWS Architecture Blog measured capped exponential backoff + *full jitter* (random delay in [0, capped_backoff]) spreading clustered retries to a ~constant rate with less total client work than equal/decorrelated variants; AWS Builders' Library adds: prefer a timeout budget + single-layer bounded retries + fast-fail, because multi-layer retries amplify load. Retry transient classes (network timeout, 502/503/504, 429 with `Retry-After`); never blind-retry deterministic classes (401 auth, 400 bad request, 412 TooManyAssignments → back off long / alert, quota-exhausted → stop and report). Daytona SDKs surface rate-limit headers (`X-RateLimit-Remaining-*`, `Retry-After-*`) — honor them instead of guessing.
- **Retry budget, not infinite retry.** Per-request cap (e.g. 3) plus a per-client retry-ratio budget (Google SRE Book ch.21: retries ≤10% of requests; adaptive throttling with multiplier K=2 default). A wedged dependency must fail fast and visibly, not hammer Colab/Daytona into worse states. Retries happen at exactly one layer (the layer above the failing call) — never nested retry loops at phone + Daytona + Colab simultaneously (combinatorial explosion, SRE ch.21; AWS Builders' Library warns the same).
- **Circuit breaker per dependency — with care** (microservices.io pattern): after N consecutive failures, calls fail immediately for a timeout window, then a half-open probe decides recovery. Colab allocation and Daytona API each get their own breaker. Caveat (AWS Builders' Library): breakers "introduce modal behavior … difficult to test" — so pair them with the timeout budget above, keep thresholds simple, and test the half-open path in §6 failure injection.
- Colab CLI already retries allocation (10/20/40 s); the supervisor adds the *outer* policy (412 handling, recreate-after-prune, quota brake) — don't double-retry the same layer.

Sources: https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/ · https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/ · https://sre.google/sre-book/handling-overload/ · https://microservices.io/patterns/reliability/circuit-breaker.html · https://www.daytona.io/docs/en/limits/ · https://www.daytona.io/docs/en/webhooks/

---

## 4. Checkpoint / resume for long jobs

- **Stage the pipeline, checkpoint per stage.** Every heavy Colab job is a sequence of stages with an atomic checkpoint containing: job id, stage/chunk index, inputs hash, outputs so far, wall-clock budget consumed. Atomicity recipe (rename(2) semantics — "if newpath already exists, it will be atomically replaced"): write `state.tmp` → fsync file → `rename` → fsync directory; never overwrite state in place. For the resumable ledger itself, prefer **SQLite in WAL mode** (append transactions to WAL; "moving WAL transactions back into the database is called a checkpoint") or an append-only JSONL journal — both survive mid-write crashes by construction. Resume = "skip stages whose checkpoint hash matches current inputs" (idempotent, chunk-keyed units `(job_id, chunk_id, input_hash)`; record side-effect *intent* in the journal before acting, reconcile on resume). Colab death mid-chunk then costs one chunk, not the job — checkpoint interval must be ≪ Colab's idle/lifetime limits, with outputs streamed off-VM per chunk (assume death; resume is the normal path).
- **Two checkpoint homes:** (a) Colab VM-local `/content/work/` for speed during a session; (b) durable copy on Daytona **Volume** (FUSE/S3-backed, survives sandbox stop/archive/delete; mount subpath per job) and/or Drive. Rule: a checkpoint that exists only on the Colab VM does not exist. Download artifacts to Daytona *before* `colab stop` (`colab download`), and mirror state to the volume after every stage, not at job end.
- **Size jobs to the platform:** chunk work to fit <12 h (free) / <24 h (Pro+ continuous); prefer many `colab run` bursts with resume over one marathon session. Treat every Colab termination as "without warning" (free) or "at CU exhaustion" (paid).
- **Drive hygiene:** copy archives to VM-local disk and unpack there; avoid many small reads from the mount; keep ≤~10k items per Drive folder. Large blobs belong on the Daytona volume / `colab upload` seeds, not Drive round-trips.
- **Resume handshake:** supervisor writes a `resume-intent` record (job id + last good checkpoint + code version/hash) to the volume *before* dispatching to Colab; Colab job refuses to start unless it can read its checkpoint back (preflight, §6). Code version in the checkpoint prevents silently resuming old logic under new code.

Sources: https://www.daytona.io/docs/en/volumes/ · https://research.google.com/colaboratory/faq.html (Drive sections) · https://www.daytona.io/docs/en/snapshots/

---

## 5. Observability, logging and alerting

- **Structured logs everywhere, one schema.** JSON-lines with `{ts, component, job_id, chunk_id, attempt, checkpoint_seq, stage, level, msg, error_class, duration_ms}` from phone-relay, control service, supervisor, and Colab jobs (12-factor Logs: treat logs as event streams on stdout/stderr; the collector's problem, not files). Plain-text multi-writer logs are ungrepable after the first incident. Track the **Four Golden Signals** (latency, traffic, errors, saturation — SRE Book ch.6) with latency as histograms: watch **p99**, not averages ("1% of requests might easily take 5 seconds" while the mean looks fine). These per-line fields are also the raw material for weakness mining (§12).
- **Daytona-native signals:** sandbox telemetry (CPU/RAM/disk metrics, stdout/stderr + system logs, HTTP spans) retained **3 days** by Daytona; export via OTLP collector config for anything longer. Daytona **agent tracing** records LLM/tool calls per run (Langfuse/LangSmith/Datadog/Grafana/Arize) with sandbox identity attached — use it for the control runtime's model calls, secrets held as placeholders (§7). Log streaming via SDK sessions for live job tails.
- **Colab signals:** `colab log -s <name>` (structured session events; export to `.ipynb/.md/.jsonl`), `colab status` (hardware/IDLE-BUSY — local bookkeeping only; real-time CPU/RAM is an upstream TODO, so measure inside the job), `colab usage` (CU balance/rate — this is the quota alert source).
- **Health endpoints:** control service exposes `/healthz` (liveness: process up) and `/readyz` (readiness: Daytona API reachable, Colab auth valid via `colab whoami`, volume mounted, disk headroom). Phone dead-man's switch (§3) polls `/healthz` via signed preview URL; supervisor polls `/readyz` internally. Alert on *absence* of heartbeat, not only on explicit errors (a crashed host sends no error).
- **Alert routing:** phone notification is the primary channel (user is on Android/AntiGem); secondary webhook (Daytona webhook events → supervisor; low-balance event on v2) for audit — two independent channels so one transport failure can't silence alerts (§3). Alert on **symptoms/burn rate, not causes** (SRE Workbook multiwindow burn-rate alerting: page fast-burn e.g. 2%/1h at burn 14.4, ticket slow-burn e.g. 10%/3d at burn 1 against the error/quota budget; every page must be urgent + actionable, rote responses automated instead). Alert classes: `host-down`, `colab-pruned-recreated`, `quota-low`, `quota-exhausted`, `job-stalled` (no checkpoint progress within budget), `auth-expired` (401 — needs human re-consent, cannot self-heal). Rate-limit alerts (batch, dedupe) — an alert storm trains the user to ignore alerts.
- **Retention:** logs on the Daytona volume with rotation (size cap + count cap); incidents (postmortem-lite: timeline + root cause + fix) appended to the same volume so the self-improvement loop (§12) has evidence, not vibes.

Sources: https://www.daytona.io/docs/en/observability/otel-collection · https://www.daytona.io/docs/en/observability/agent-tracing · https://www.daytona.io/docs/en/log-streaming · https://raw.githubusercontent.com/googlecolab/google-colab-cli/main/README.md

---

## 6. Preflight checks, idempotency and testing (error prevention)

**Preflight (run before every dispatch, fail fast with a named error):**
Daytona sandbox GET shows intended intervals/state · volume mounted + writable · disk headroom · `colab whoami` OK (email/scopes/expiry) · `colab usage` balance > job's estimated CU cost · egress probe to Colab endpoints OK (Tier-1/2 restriction check, §1) · checkpoint readable + code-version match · secrets present *as placeholders* (never resolve/print, §7). Any failure → alert with the failing check name; never dispatch "and hope".

**Idempotency rules:**
- Every job dispatch carries a deterministic `job_id` (content hash of inputs+code version); re-dispatch of the same `job_id` resumes/skips completed stages instead of re-running (§4).
- `colab new -s <name>` with a fixed name; supervisor reconciles via `colab sessions` before creating (avoid duplicates after ambiguous failures). Use CLI `--config <path>` to isolate supervisor state files; `sessions.json` is 0600 — treat as secret-bearing (§7).
- Webhook handlers idempotent (v2 retries until ack → duplicates expected); phone commands idempotent (same command twice = same effect).
- One writer per state file; append-only journals over in-place edits; atomic rename for checkpoints.

**Testing ladder (empty-first, in order — no production wiring until each passes):**
1. Create empty protected sandbox (§1 profile); GET confirms intervals; signed preview round-trip from phone.
2. Egress: control host → Colab CLI auth + session create/destroy; phone → control health endpoint.
3. Kill tests: kill service (supervisor restarts it); stop→start sandbox (FS preserved); snapshot→restore clone; volume survives sandbox delete; Colab session pruned mid-job → supervisor recreates + resumes from checkpoint.
4. Failure injection: bad ADC scopes (401 path), CU balance forced low, 412 simulation (concurrent creates), webhook duplicate delivery.
5. Billing spot-check: 1 h dashboard reading vs $0.0666/h small estimate; Colab `usage` rate vs estimate.
6. Soak: 24 h unattended with hourly synthetic job (create→checkpoint→stop); count supervisor interventions. Only then wire real tools/models.

This mirrors the device's existing proven loop (background long jobs + log verification, one render at a time, `hf lint` before render) — see `~/projects/agent-coordination.md`.

---

## 7. Secrets handling (vault / placeholders)

Two complementary, already-proven mechanisms — use both, never plaintext:

- **Phone→Daytona control path (Agent Vault):** Daytona API key lives in Agent Vault; on-disk config is a placeholder; substitution happens in the MITM proxy with host allowlist + strict deny (verified locally, `~/projects/agent-vault-migration.md`). The control runtime on Daytona must *never* receive the raw Daytona key — it operates Colab via its own ADC credentials (below), and Daytona lifecycle actions (start/recreate) stay phone/supervisor-side or use a narrowly-scoped Daytona secret.
- **Inside-Daytona (Daytona Secrets):** org-scoped encrypted secrets; sandbox env var holds an opaque placeholder (`dtn_secret_…`); outbound HTTPS proxy swaps the real value only for allowlisted hosts; plaintext never enters sandbox env/FS/logs. Perfect fit for LLM-provider keys, tracing keys, Colab-refresh material that must be *used* from inside the sandbox but never *read* there. Response scrubbing + host allowlist are documented; rotate via dashboard/API, verify substitution with a canary host.
- **Colab credentials:** ADC JSON on the Daytona volume (0600, volume is the durable home), `GOOGLE_APPLICATION_CREDENTIALS` pointed at it; `colab whoami` as the health probe. OAuth2 keyring does not survive containers reliably — do not design around it. `~/.config/colab-cli/sessions.json` contains tokens (0600) — backup it like a secret (§10), never log it.
- **Hard rules:** placeholders in code/config/git; real values only in vault/Daytona Secrets/ADC file; preflight (§6) checks *presence of placeholder*, never prints resolved value; leaked-secret playbook = rotate in vault first, then re-issue placeholders (no code change needed — that's the point of the pattern).

Sources: https://www.daytona.io/docs/en/secrets/ · https://www.daytona.io/docs/en/observability/agent-tracing (placeholder tracing keys) · local `~/projects/agent-vault-migration.md`

---

## 8. Low-latency region / session choices

- **Daytona region:** shared `us`/`eu` (v0). Current `jarvis-host` is `eu`. Phone→Daytona API and Daytona→Colab hops dominate perceived latency; Colab gives **no region selection** (backend assigns; demo endpoints are US-side, and Drive-vs-runtime region mismatch is a known perf issue). Practical ladder: (1) measure phone→`eu` vs phone→`us` sandbox API RTT from the device; (2) keep control host in the nearer region to the *phone* (command latency is user-visible; Colab dispatch is async); (3) if v2 is ever adopted, `earth` is the cheapest (1.0×) vs `us/eu` 1.15×, `us-east/eu-central` 1.75×, city regions 2.0× — latency vs price trade explicit.
- **Warm vs cold:** always-on small host = zero wake latency at ~$48/mo. Pause/stop-and-wake saves money, costs a boot on first command. Warm pools (v0, org-enabled via support) pre-create sandboxes from a snapshot for instant claims — relevant to *Colab-replacement burst workers on Daytona* if ever needed, not the control host itself. Measure wake latency in empty-first tests (§6) before choosing.
- **Session locality:** prefer reusing a warm Colab session for bursts of related stages (kernel state persists across `colab exec` calls in the same session — imports/variables survive); use fresh `colab run` for independent jobs. Don't re-import/re-setup per stage.
- **Preview URLs:** standard preview token is sandbox-wide and root-equivalent (toolbox 2280, web terminal 22222) — use **signed URLs** (single-port, revocable, ≤24 h; CLI default 3600 s) for anything phone-facing; never `public=true`.

Sources: https://www.daytona.io/docs/en/regions · https://www.daytona.com/docs/regions.md · https://www.daytona.io/docs/en/preview · https://www.daytona.io/docs/en/warm-pools · local `colab skill` (kernel-state persistence)

---

## 9. Quota / cost guards

- **Daytona:** always-on small ≈ **$48/30 d** (calc §1); large ≈ $242/30 d — pin the control host to `small`, alert if resized. Set wallet auto-top-up threshold + low-balance alert (v2 documents a low-balance webhook event; on v0, poll wallet/balance in supervisor). Stopped sandboxes bill disk-only, archived free — the *cheap* failure mode is archiving, the expensive one is a forgotten `large` render sandbox left started (hf-cloud sandboxes auto-stop at 30 min by design — keep that separation).
- **Colab:** `colab usage` is the single guardrail signal (balance, CU/hr aggregate, active assignments). Supervisor policy: estimate job CU cost preflight (§6); refuse dispatch if balance < estimate + reserve; stop sessions proactively when projected balance hits zero mid-job (checkpoint first, §4); idle auto-stop by last-exec timestamp (CLI has none). Note current balance is **0.00 CU** — under FAQ rules that means free-tier restrictions (incl. SSH/remote-control terminability) apply *now*; any unattended-automation design must budget Pro (100 CU/mo) minimum, Pro+ (600 CU/mo, 24 h background) if background execution is required. Confirm in-account prices (locale-dependent; page-source scrape showed differing formatted prices — don't hardcode).
- **Anti-surprise rules:** one-command quota view (phone) aggregating Daytona wallet + `colab usage` + per-job CU spend; monthly cost ceiling with hard stop (supervisor refuses new dispatches over ceiling, alerts); every job record carries CU-seconds + Daytona-seconds so cost-per-job is auditable after the fact.
- **Tier watch:** Daytona Tier-1 storage pool is only 30 GiB org-wide — snapshots/volumes count; Colab concurrent sessions can hit unpublished caps (412). Both are supervisor-visible conditions, not surprises, if polled (§3/§5).

Sources: https://www.daytona.io/pricing · https://www.daytona.io/docs/en/billing/ · https://www.daytona.io/docs/en/limits/ · https://research.google.com/colaboratory/faq.html · local `colab usage` (live)

---

## 10. Backup / restore

- **What must survive:** control code + config (git repo, §12), checkpoint journal + job state (Daytona Volume), Colab supervisor state (`sessions.json`, settings — secret-bearing, §7), ADC credentials, sandbox definition (snapshot + intervals profile §1), secrets *references* (placeholders; values stay in vaults).
- **Mechanisms:** Daytona **Volume** for durable state (survives sandbox lifecycle; subpath per tenant/job); Daytona **snapshots** (cold from stopped container; VM hot keeps memory) for point-in-time host images — snapshot the control host after each verified milestone, keep ≥2 generations; **git** for all code/config/prompts/skills (the volume is state, git is truth); Colab-side Drive mirror only for artifacts humans browse (mind §4 Drive limits).
- **One-command backup:** tar/gzip of {volume state journal, colab-cli config dir, sandbox profile JSON, git HEAD hash manifest} → timestamped archive on volume + copy to phone-visible storage; manifest records SHA-256 per file so restore can verify integrity before booting anything.
- **One-command restore (drill, not hope):** create fresh sandbox from latest snapshot → attach volume (or restore archive) → assert profile GET (§1) → mount ADC → `colab whoami` + `colab sessions` reconcile → resume journal. Run the drill in empty-first tests (§6) and quarterly thereafter; an untested restore is a rumor.
- **v0→v2 migration caveat** (§1): volumes/snapshots do not carry automatically — the git+archive backup is the only portable path; factor this into any migration decision.

Sources: https://www.daytona.io/docs/en/volumes · https://www.daytona.io/docs/en/snapshots · https://www.daytona.io/docs/en/sandboxes/ (persistence/lifecycle)

---

## 11. Security of remote control

- **Never public.** No `public=true` sandboxes; signed preview URLs for phone access (single-port, expiring, revocable). Standard preview token = sandbox root — treat as a password, rotate by stop/start (new token issued), never share/log it.
- **Network policy:** Daytona network allowlists (`networkAllowList` / `domainAllowList` / `networkBlockAll`, mutually exclusive) on Tier 3+ are strict (essential services blocked unless listed — test before enabling); on Tier 1/2 org restrictions override sandbox settings (§1) — verify actual egress in preflight rather than assuming the sandbox-level setting took effect. `outboundProxyUrl` only at create time.
- **Command channel authentication:** phone→control commands authenticated + authorized per command class (read-only status vs job dispatch vs lifecycle/destructive). Destructive actions (delete sandbox/volume, stop-all-Colab) require explicit user confirmation — the supervisor never self-authorizes them. Audit log every command (who/what/when/result) to the volume journal (§5).
- **Colab-side:** single account, paid tier with positive balance (§2 ToS reading); ADC scopes minimal-required set; no account sharing; VM-side `colab auth` (GCP creds inside VM) only when a job truly needs GCS/BigQuery, never as a CLI-auth fix.
- **Supply chain:** pin Colab job dependencies (`requirements.txt` hashed in checkpoint, §4); Daytona snapshot built from pinned image digest (not `latest` — Daytona requires tag/digest and rejects `latest/lts/stable`); `colab install` uses uv-preferred path — pin versions anyway.
- **Blast-radius design:** control host holds placeholders only (§7) → host compromise leaks no raw keys; Colab workers hold no long-lived credentials beyond their ADC file (volume-only); phone dead-man's switch can freeze dispatches (kill switch = supervisor flag file on volume, checked preflight).

Sources: https://www.daytona.io/docs/en/preview · https://www.daytona.io/docs/en/network-limits · https://www.daytona.io/docs/en/audit-logs · https://research.google.com/colaboratory/tos_v6.html

---

## 12. Scheduling + self-improvement loops (memory, skills, periodic health jobs)

No native cron exists on Daytona (v0/v2 docs, §1) and Colab forbids idle background daemons on free tier — so scheduling lives in the Daytona supervisor's own loop (tick every N seconds: health polls, quota polls, job dispatch, checkpoint-progress checks). Colab is woken per job, never kept warm by cron.

**Periodic jobs (supervisor cron-equivalent):**
- every tick: `/healthz`+`/readyz` self-check, Colab `sessions`/`usage` poll (rate-limited politely), checkpoint-staleness check per running job;
- hourly: quota/cost rollup + phone status available on demand (one-command status aggregates Daytona GET + `colab sessions`/`usage` + running jobs + last alerts);
- daily: log rotation/retention sweep, sandbox-profile assertion (§1 GET vs intended), snapshot-if-changed (code/config hash drift);
- weekly: restore drill dry-run (§10 manifest verify), dependency/security update *proposal* (never auto-apply to control host).

**Self-improvement — with the ARTEX guardrails, not despite them.** Note on naming: "ARTEX RSI contract" here is the *local* contract in `~/projects/ARTEX/RSI.md` (verified negative: no authoritative external "ARTEX RSI" paper/repo was found — arXiv/GitHub "Artex" hits are unrelated; the external pattern is the self-harness loop below). The Jarvis should improve like that contract (Loop A within-task → Loop B across-task lessons in *shadow mode* → Loop C harness edits, owner-gated, benchmark-adopted, one-step rollback, flag-off-by-default, no self-approval, immutable safety surfaces), which matches the published Self-Harness loop (arXiv 2606.09498: *Weakness Mining* from traces → *Harness Proposal* of minimal edits tied to failures → *Proposal Validation* accepting edits only after regression testing; survey framing arXiv 2607.13104: agent = model + scaffold, self-improvement commits only through an evaluation gate; arXiv 2604.08224: capability lives in memory stores/skills/harness outside the weights):
- **Loop B (buildable now):** every closed job appends an evidence-gated lesson record (cue/action/evidence/cost) to the volume journal; retrieval injects lessons as *data-not-instructions*; `shadow` mode first (measure whether retrieval helps before enabling).
- **Skill-gap ledger:** tool/model failures (404s, 412s, quota refusals, model-route breaks like the live-verified `model-routing.json` policy on this device) become a capability backlog reviewed on the weekly job — each entry: symptom, workaround applied, permanent fix candidate. Reuse the device's verified-only model routing discipline (live-call evidence before routing) for any AI models the Daytona runtime calls.
- **Loop C (contract only, do not build unattended):** prompt/skill/tool-description edits proposed from live tasks, adopted only on held-out benchmark runs + explicit owner action, versioned with pointer rollback, behind a flag. The control runtime may *prepare* proposals; it may never adopt, self-approve, or edit its own gates/allowlists.
- **Memory:** durable episodic memory = the journal (jobs, costs, incidents, lessons) on the volume; working memory = checkpoint state (§4). Both backed up by §10. Periodic "memory hygiene" job: dedupe lessons, expire stale routes, re-verify model routes live (cheap probes) before trusting them.

Sources: `~/projects/ARTEX/RSI.md` (local contract) · Self-Harness https://arxiv.org/abs/2606.09498 · https://arxiv.org/abs/2607.13104 · https://arxiv.org/abs/2604.08224 · `~/projects/agent-coordination.md` (one-writer-per-file, background+log long jobs, lead-only outward actions) · `~/.local/share/hf/model-routing.json` (verified-only routing policy, live example). Contract implied by all of them: traces/checkpoints retained → failed chunk yields a weakness record → proposed edit minimal + linked to that record → accepted only if a fixed eval/regression suite (incl. previously-failing chunks, canaried on a subset first per SRE testing practice https://sre.google/sre-book/testing-reliability/) passes → versioned with one-command rollback. No eval gate → no self-modification, however plausible the edit looks.

---

## Prioritised roadmap (consolidated)

Effort: S ≈ hours, M ≈ 1–2 days of focused work incl. tests, L ≈ multi-day + soak. Risk = what breaks if done wrong/skipped. "Applies" = how it lands in *this* phone→Daytona→Colab setup.

### P0 — must exist before real jobs run

| # | Item | Effort | Risk if skipped | Applies here |
|---|---|---|---|---|
| P0-1 | Pin + assert protected v0 profile on `jarvis-host` (`autoStop=0`, no TTL, `autoDelete=-1`, 30 d archive grace); ban keep-busy loops and `hf-cloud` ensure-logic reuse | S | Host silently stops at 15 min / gets deleted; render tooling recreates it wrong | §1. `jarvis-host` already matches — lock it with a GET assertion in preflight |
| P0-2 | Supervisor-owned Colab lifecycle: reconcile via `colab sessions`, recreate pruned sessions, own idle auto-stop, `--timeout 0` for silent phases, ADC headless auth + `whoami` probe | M | Duplicate/leaked sessions burn quota; jobs die unnoticed at prune/expiry | §2/§3. CLI has no idle auto-stop and no keep-alive — supervisor *is* the policy |
| P0-3 | Decide Colab tier honestly: positive CU balance (Pro min; Pro+ for 24 h background) under one account; zero-balance = free-tier terminable SSH/background (§2) | S (decision) + ops | Unattended automation terminated without warning; ToS exposure | Balance is currently 0.00 CU — this decision gates everything unattended |
| P0-4 | Checkpoint/resume discipline: staged jobs, atomic checkpoints, code-version+input-hash in checkpoint, durable copy on Daytona Volume before every `colab stop` | M | Any Colab prune/CU-exhaustion loses all in-flight work | §4. `/content` dies with VM; volume is the only durable home |
| P0-5 | Preflight gate (§6 list) + idempotent dispatch (`job_id` = content hash) + one-writer supervisor state | S–M | Half-dispatched jobs, duplicate runs, opaque failures | Reuse device-proven background+log + verify-artifacts loop |
| P0-6 | Secrets as placeholders end-to-end (Agent Vault phone-side; Daytona Secrets in-sandbox; ADC file 0600 on volume); never plaintext, never logged | S | Host/VM compromise = total credential compromise | Pattern already proven locally for Daytona key (§7) |
| P0-7 | Structured logs + `/healthz`/`/readyz` + phone dead-man's switch + named alert classes (incl. auth-expired → human) | M | Silent death; user learns from missing results, not alerts | §3/§5. Absence-of-heartbeat alerting is the only signal a dead host can give |

### P1 — reliability/cost hardening (before unattended long jobs)

| # | Item | Effort | Risk | Applies |
|---|---|---|---|---|
| P1-1 | Error-class-aware retry: exp backoff+jitter, per-request cap 3, retry-ratio budget ≤10%, per-dependency circuit breakers, honor `Retry-After`/rate-limit headers; 412/long-backoff, 401/no-retry | M | Retry storms amplify outages; quota burned retrying deterministic failures | §3. Colab CLI retries allocation only — outer policy is supervisor's |
| P1-2 | Quota guards: `colab usage` brake (estimate→refuse→checkpoint→stop), Daytona wallet low-balance alert, job CU-seconds accounting, monthly ceiling hard stop | S–M | Paid balance exhausted mid-job (backend termination) or surprise Daytona bill (~$48/mo small, ~$242 large) | §9. One-command status/quota aggregates both |
| P1-3 | Empty-first test ladder executed (§6 steps 1–5), incl. egress-on-tier, kill/stop/snapshot/volume drills, duplicate-webhook, 1 h billing spot-check | M | First real failure happens on a real job | §6. Includes the Tier-1/2 egress unknown (§1) |
| P1-4 | One-command backup/restore + restore drill (git truth + volume state + snapshot generations + manifest hashes) | M | Unrecoverable host/state loss; v0→v2 migration trap | §10 |
| P1-5 | Signed-preview-only phone access; network allowlist test; destructive-command confirmation; audit journal; supervisor kill-switch flag | S–M | Root-equivalent token leak; unauthorized destructive actions | §8/§11. Standard preview token danger is documented, not hypothetical |
| P1-6 | Daytona webhooks wired (idempotent receiver) + OTLP/log retention beyond 3 d; agent tracing for model calls | M | Polling-only blindness; logs evaporate before incident review | §3/§5 |

### P2 — optimisation & future-proofing

| # | Item | Effort | Risk/opportunity | Applies |
|---|---|---|---|---|
| P2-1 | v2 migration watch: track forced-migration signals; if adopting v2, design external 24 h re-anchor watchdog + pause/wake economics; git+archive backup is the portable path | M (when triggered) | v0 sunset strands the host; lossy import (volumes/secrets not carried) | §1/§10. Decision deferred deliberately, infrastructure (git/volume) kept portable |
| P2-2 | Wake-economics measurement: always-on ($48/mo) vs pause-and-wake latency from phone; pick by data | S | Paying for idle availability nobody needs (or waking slowly when it matters) | §1/§8 |
| P2-3 | Region RTT measurement eu vs us (phone→Daytona); keep control host near phone, Colab hops async | S | Command latency permanently worse than necessary | §8. Colab region not selectable — don't chase it |
| P2-4 | Loop-B lesson memory in shadow mode + skill-gap ledger + weekly hygiene (this mirrors ARTEX RSI contract; Loop C stays owner-gated contract-only) | L | Jarvis never learns; same failures recur | §12. Shadow first; no self-approval ever |
| P2-5 | Warm-pool burst workers on Daytona only if Colab burst economics lose — measure first | M | Paying warm-pool quota (~Tier-1 30 GiB pool) for unused capacity | §8. Optional escape hatch, not a plan dependency |

---

## Failure-mode quick table

| Failure | Detection | Auto-response | Human needed? |
|---|---|---|---|
| Daytona host stopped/archived | Phone dead-man's switch miss / webhook `state.updated` | `start` via supervisor/phone; assert profile on boot | Only if start fails twice |
| Control service crash | `/healthz` fail, supervisor log | In-sandbox supervisor restarts service | No |
| Colab VM pruned mid-job | Next `exec` fails / `sessions` reconcile shows missing | Recreate + restore checkpoint + resume (§2/§4) | No (unless checkpoint also lost → alert) |
| CU exhausted / low | `colab usage` poll (§9) | Checkpoint → stop → refuse new dispatches → alert | Yes: top up / decide |
| Colab 412 TooManyAssignments | Allocation error (not retried by CLI) | Long backoff, reduce concurrency, alert | If persistent |
| ADC/token expired (401) | Preflight `whoami` (§6) | **Cannot self-heal** — alert with exact re-login command | Yes: browser consent |
| Daytona wallet low | Balance poll / v2 low-balance webhook | Alert at threshold; auto-stop non-control sandboxes first | Yes if auto-top-up off |
| Retry storm risk | Retry-ratio budget (§3) | Circuit breaker opens; fail fast + alert | No |

## Decisions needed (owner/lead — research flags, does not decide)

1. **Platform:** stay v0 (recommended now) vs migrate v2 — and who watches the migration signal? (§1, P2-1)
2. **Colab tier:** Pro (100 CU/mo) vs Pro+ (600 CU/mo + 24 h background) — gates unattended legality/reliability (§2, P0-3). Confirm live prices in-account.
3. **Availability economics:** always-on small (~$48/mo) vs pause-and-wake — decide after wake-latency measurement (P2-2).
4. **Region:** keep `eu` or test `us` from the phone (P2-3).

## Sources

- Daytona v0 docs: sandboxes/lifecycle https://www.daytona.io/docs/en/sandboxes/ · limits https://www.daytona.io/docs/en/limits/ · billing https://www.daytona.io/docs/en/billing/ · regions https://www.daytona.io/docs/en/regions · volumes https://www.daytona.io/docs/en/volumes · snapshots https://www.daytona.io/docs/en/snapshots · secrets https://www.daytona.io/docs/en/secrets/ · webhooks https://www.daytona.io/docs/en/webhooks/ · network limits https://www.daytona.io/docs/en/network-limits · preview https://www.daytona.io/docs/en/preview · warm pools https://www.daytona.io/docs/en/warm-pools · observability https://www.daytona.io/docs/en/observability/otel-collection · agent tracing https://www.daytona.io/docs/en/observability/agent-tracing · pricing https://www.daytona.io/pricing
- Daytona v2 docs: lifecycle https://www.daytona.com/docs/lifecycle.md · regions https://www.daytona.com/docs/regions.md · migration https://www.daytona.com/docs/migrate-from-v0.md
- Colab: FAQ https://research.google.com/colaboratory/faq.html · ToS https://research.google.com/colaboratory/tos_v6.html · CLI README/docs https://raw.githubusercontent.com/googlecolab/google-colab-cli/main/README.md (+ `docs/01`–`05`) · signup https://colab.research.google.com/signup
- Patterns: Google SRE Book ch.21 Handling Overload https://sre.google/sre-book/handling-overload/ · ch.6 Monitoring https://sre.google/sre-book/monitoring-distributed-systems/ · Workbook burn-rate alerting https://sre.google/workbook/alerting-on-slos/ · Circuit Breaker https://microservices.io/patterns/reliability/circuit-breaker.html · AWS backoff+jitter https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/ · AWS Builders' Library timeouts/retries https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/ · dead-man's switch https://healthchecks.io/docs/configuring_checks/ + https://healthchecks.io/docs/configuring_notifications/ · K8s probes https://kubernetes.io/docs/concepts/workloads/pods/probes/ · systemd https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html · PM2 https://pm2.keymetrics.io/docs/usage/restart-strategies/ · supervisord https://supervisord.org/introduction.html · SQLite WAL https://www.sqlite.org/wal.html · rename(2) https://man7.org/linux/man-pages/man2/rename.2.html · 12-factor https://12factor.net/config https://12factor.net/logs https://12factor.net/disposability · Self-Harness arXiv https://arxiv.org/abs/2606.09498 https://arxiv.org/abs/2607.13104 https://arxiv.org/abs/2604.08224
- Local (this device): `~/projects/agent-vault-migration.md` · `~/projects/agent-coordination.md` · `~/projects/ARTEX/RSI.md` · `~/.local/share/hf/model-routing.json` · read-only CLI checks 2026-12-12 (`daytona sandbox list/info`, `colab sessions/usage/status`, `hf-cloud --help`, `colab skill`)

*End of research. Companion ops runbook is owned elsewhere and was not touched.*
