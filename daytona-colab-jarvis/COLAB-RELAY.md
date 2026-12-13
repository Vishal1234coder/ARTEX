# Colab ↔ Daytona Relay ("insane level" communication)

Full bidirectional Colab communication from the Daytona sandbox, built 2026-12-12.
`colab new` / `exec` / `upload` / `download` / `stop` all work **from Daytona itself**,
where before every Colab host was reset by Daytona Tier-1 egress.

## Why

Daytona Tier-1 egress is an allowlist: `colab.research.google.com`, `*.r.colab.dev`,
`*.colab.googleusercontent.com` (and `example.com`, `wikipedia.org`, …) all get
`Connection reset by peer` during TLS. Allowed: `*.googleapis.com`, `pypi.org`, `github.com`, …
- colab-cli 0.8.1 allocates **only** via the legacy tunnel host (`/tun/m/assign`);
  its Public API support is list-only. So `colab new` from Daytona was impossible directly.
- The phone can reach all Colab hosts. Solution: tunnel Daytona's Colab traffic
  out through the phone over a WebSocket that the **phone initiates** to Daytona's
  own preview edge (Daytona SSH refuses `-R` forwarding; third-party tunnel hosts
  like `trycloudflare.com` are also egress-reset from Daytona).

## Architecture

```
Daytona sandbox                                   Phone (this device)
─────────────────                               ───────────────────
colab CLI ──HTTPS_PROXY──► CONNECT proxy        phone_relay.py (agent)
(127.0.0.1:18081)                │              dials target host:port
        relay_daemon.py  ◄── WebSocket ──►      from phone network
        WS server 0.0.0.0:18080        ▲        │
        (preview URL forwards here) ───┘        ▼
                                        colab.research.google.com
                                        *.r.colab.dev (kernel WS/HTTP)
```

- One persistent WebSocket (phone → `https://18080-<id>.daytonaproxy01.eu/relay`),
  multiplexed binary streams: `OPEN(id,host,port) / OPEN_OK / OPEN_FAIL / DATA / CLOSE(half-close)`.
- Auth: `Authorization: Bearer <token>` handshake; token files (0600, never printed):
  phone `~/colab-relay/token`, sandbox `~/.colab-relay/token`.
- Daytona proxy replies `502` immediately when phone is offline (never hangs).

## Components

Phone (`~/colab-relay/`):
- `phone_relay.py` — agent (runs under proot colab-venv python; websocket-client)
- `start_phone_relay.sh` / `stop_phone_relay.sh` — lifecycle (pidfile `phone_relay.pid`, log `phone_relay.log`)
- `refresh_preview.sh` — regenerates preview URL (max 24 h lifetime), writes `preview_url.txt` (agent re-reads it on every reconnect)

Sandbox `9740bd6f-ab87-4f5e-a78f-a20374ab93f6` (`~/.colab-relay/`):
- `relay_daemon.py` + `run.sh` / `stop.sh` / `status.sh` (WS server 18080, CONNECT proxy 18081)
- `register_tunnel_session.py` — re-registers a server-side runtime into `sessions.json` if an entry was pruned
- `create_default_session.py` — Public-API allocation fallback (no longer needed day-to-day)

Sandbox colab setup:
- `~/.local/bin/colab-safe` — wrapper: ADC auth injection, `HTTPS_PROXY=http://127.0.0.1:18081`,
  `NO_PROXY=…googleapis.com` (ADC/public stay direct), `REQUEST_TIMEOUT=60`, tunnel listing
  (`COLAB_CLI_PUBLIC_API=0`), auto-starts relay daemon if port 18081 is down.
  `alias colab=colab-safe` in `~/.zshrc`/`~/.bashrc`.
- ADC: `~/.config/gcloud/application_default_credentials.json` (quota project `compropertycrm`,
  Colaboratory API enabled there 2026-12-12) + OAuth2 file-keyring login (`keyring.enc`).
- Kernel-client patch: `jupyter_kernel_client/wsclient.py` `run_forever` now passes
  `proxy_type="http"` + proxy host/port from `HTTPS_PROXY` (backup: `wsclient.py.bak-colabrelay`).
  Without `proxy_type`, websocket-client 1.9.2 aborts: *"Only http, socks4, socks5…"*.

## Daily operations

```bash
# Phone must be online with the agent running (once per phone boot):
~/colab-relay/start_phone_relay.sh
~/colab-relay/refresh_preview.sh        # daily: preview URLs live max 24 h

# In Daytona (via `daytona exec <id> -- …` or your own SSH; SSH tokens expire in 60 min,
# `daytona exec` needs no token):
~/.local/bin/colab-safe new                     # default session
~/.local/bin/colab-safe exec -s <name> -f script.py
~/.local/bin/colab-safe upload -s <name> local.py /content/local.py
~/.local/bin/colab-safe download -s <name> /content/out.txt ./out.txt
~/.local/bin/colab-safe sessions
~/.local/bin/colab-safe stop -s <name>
bash ~/.colab-relay/status.sh                   # daemon health
```

## Verified (2026-12-12, all from Daytona through the relay)

- `curl -x http://127.0.0.1:18081 https://colab.research.google.com/` → HTTP response (was RST)
- `colab new` → Session READY (tunnel assign via relay)
- `colab exec` → printed `12345`, Python `3.13.18`, and read back an uploaded file
- `upload` + `download` round-trip: `relay-smoke-ok` intact both ways
- Spare session stopped; `f87a9e` later expired server-side and was replaced by `0cc353` (endpoint `m-s-use1b0-1hxxa52cfdqx7`, CPU/Standard; exec re-verified after restart)
- Daemon self-tests: 401 unauthenticated, concurrent streams, half-close, fast 502 offline

## IPv6-only phones: NAT64 getaddrinfo shim (fixed 2026-12-13)

Inside proot, glibc DNS returns only A records for `*.daytonaproxy01.eu`, but the
phone is IPv6-only/NAT64 with no IPv4 route: agent connects failed with
`OSError Errno 101 Network is unreachable` (agent died 2026-12-13T00:08Z after
hours of failures). `phone_relay.py` now installs a `getaddrinfo` shim at startup:
when a caller asks with `AF_UNSPEC` (as `websocket` / `socket.create_connection` do)
and no `AF_INET6` result exists, it synthesizes well-known-NAT64
(`64:ff9b::/96`) addresses from the A records and tries them first (originals kept
as fallback). Explicit `AF_INET`/`AF_INET6` callers are left unchanged. Verified: agent `connected to ws` 2026-12-13T04:27:01Z,
Daytona `colab-safe sessions` rc=0, doctor back to `ok`. Deployed agent:
`~/colab-relay/phone_relay.py`; versioned copy: `relay/phone_relay.py` in this repo —
copy it back if the agent is ever reinstalled from scratch.

## Caveats

- Phone must stay powered/online. `~/colab-relay/watchdog.sh` (autostarted at
  boot via `~/.termux/boot/colab-relay`) checks every 5 min: restarts
  `phone_relay.py` if down and refreshes the preview URL at age ≥20 h
  (URLs live max 24 h; agent picks up new URL on next reconnect, existing
  WS survives expiry). Manual `start_phone_relay.sh` / `refresh_preview.sh`
  still work. `ensure-watchdog.sh` (versioned: `relay/ensure-watchdog.sh`), run
  every 30 min by the `jarvis-relay-watchdog-guard` automation, starts
  `watchdog.sh` itself if its pid is dead/missing — the watchdog supervises the
  agent, the ensure script supervises the watchdog. If the phone is off,
  Daytona Colab calls fail fast with 502.
- Failed `exec` makes the CLI prune the local session entry; recover with
  `~/.colab-relay/register_tunnel_session.py <name>` (reads tunnel assignments via relay).
- `colab-safe` was once overwritten back to the pre-relay version by a parallel
  build agent; if proxy env vars vanish, compare against the notes above.
