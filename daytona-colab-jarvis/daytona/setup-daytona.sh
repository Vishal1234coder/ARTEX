#!/usr/bin/env bash
# Idempotent setup & restore script for Daytona jarvis-host (lightweight control plane).
set -euo pipefail

export PATH="$HOME/.local/bin:/usr/local/bin:/usr/local/py-utils/bin:/usr/local/share/nvm/current/bin:$PATH"
STAGE_DIR="${1:-$HOME/jarvis_bundle}"

mkdir -p \
  "$HOME/.local/bin" \
  "$HOME/.local/agent-vault" \
  "$HOME/.local/share/hf" \
  "$HOME/.config/colab-cli" \
  "$HOME/.config/daytona" \
  "$HOME/.config/opencode" \
  "$HOME/.kaggle" \
  "$HOME/jarvis/bin" \
  "$HOME/jarvis/config" \
  "$HOME/jarvis/state/jobs" \
  "$HOME/jarvis/logs"

# 1) Install google-colab-cli 0.8.1 idempotently
if ! command -v colab >/dev/null 2>&1; then
  uv tool install google-colab-cli==0.8.1 >/tmp/colab_install.log 2>&1 || \
    pip install --user google-colab-cli==0.8.1 >/tmp/colab_install.log 2>&1
fi

# 2) Install Agent Vault 0.40.2 (linux_amd64) idempotently
if [ ! -x "$HOME/.local/agent-vault/agent-vault" ]; then
  curl -sSL -o /tmp/agent-vault.tar.gz \
    "https://github.com/Infisical/agent-vault/releases/download/v0.40.2/agent-vault_0.40.2_linux_amd64.tar.gz"
  tar -xzf /tmp/agent-vault.tar.gz -C "$HOME/.local/agent-vault"
  rm -f /tmp/agent-vault.tar.gz
  chmod +x "$HOME/.local/agent-vault/agent-vault"
fi

cat > "$HOME/.local/bin/agent-vault" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
REAL="$HOME/.local/agent-vault/agent-vault"
is_run=false
if [ "${1:-}" = "run" ]; then is_run=true; elif [ "${1:-}" = "vault" ] && [ "${2:-}" = "run" ]; then is_run=true; fi
if [ "$is_run" != "true" ]; then exec "$REAL" "$@"; fi
idx=-1; args=("$@")
for i in "${!args[@]}"; do if [ "${args[$i]}" = "--" ]; then idx=$i; break; fi; done
if [ "$idx" -lt 0 ] || [ $((idx + 1)) -ge ${#args[@]} ]; then exec "$REAL" "$@"; fi
before=("${args[@]:0:$idx}"); cmd=("${args[@]:$((idx + 1))}")
exec "$REAL" "${before[@]}" -- /bin/sh -c '
export http_proxy="${HTTP_PROXY:-}"
export https_proxy="${HTTPS_PROXY:-}"
export all_proxy="${ALL_PROXY:-${HTTPS_PROXY:-}}"
export no_proxy="${no_proxy:-${NO_PROXY:-}}"
exec "$@"
' sh "${cmd[@]}"
EOF
chmod +x "$HOME/.local/bin/agent-vault"

# 3) Install colab_file_keyring.py into colab's Python site-packages (headless Linux keyring)
if [ -f "$STAGE_DIR/colab_file_keyring.py" ]; then
  COLAB_PY=$(head -1 "$(command -v colab)" | sed 's/^#!//')
  if [ -x "$COLAB_PY" ]; then
    SITE_PKG=$("$COLAB_PY" -c "import site; print(site.getsitepackages()[0])")
    cp "$STAGE_DIR/colab_file_keyring.py" "$SITE_PKG/colab_file_keyring.py"
    "$COLAB_PY" -c "import cryptography" 2>/dev/null || uv pip install --python "$COLAB_PY" cryptography >/tmp/crypto_install.log 2>&1 || true
  fi
fi

# 4) Install binaries & configs (never overwrite existing state unless absent)
if [ -d "$STAGE_DIR/bin" ]; then
  cp "$STAGE_DIR/bin/colab-safe" "$HOME/.local/bin/colab-safe"
  cp "$STAGE_DIR/bin/jarvis-ctl" "$HOME/jarvis/bin/jarvis-ctl"
  ln -sf "$HOME/jarvis/bin/jarvis-ctl" "$HOME/.local/bin/jarvis-ctl"
  chmod +x "$HOME/.local/bin/colab-safe" "$HOME/jarvis/bin/jarvis-ctl"
fi

if [ -d "$STAGE_DIR/hf" ]; then
  for f in "$STAGE_DIR/hf/"*; do
    [ -f "$f" ] || continue
    bn=$(basename "$f")
    cp "$f" "$HOME/.local/bin/$bn"
    chmod +x "$HOME/.local/bin/$bn"
  done
fi

if [ -d "$STAGE_DIR/config" ]; then
  cp "$STAGE_DIR/config/opencode.daytona.json" "$HOME/.config/opencode/opencode.json"
  cp "$STAGE_DIR/config/vault-placeholders.json" "$HOME/jarvis/config/vault-placeholders.json"
  cp "$STAGE_DIR/config/model-routing.json" "$HOME/.local/share/hf/model-routing.json"
  if [ ! -f "$HOME/jarvis/state/config.json" ]; then
    cp "$STAGE_DIR/config/jarvis-config.json" "$HOME/jarvis/state/config.json"
  fi
fi

# Restore backed-up state snapshots if present and not already populated
if [ -d "$STAGE_DIR/restore_state" ]; then
  cp -rn "$STAGE_DIR/restore_state/." "$HOME/jarvis/state/" 2>/dev/null || true
fi

# 5) Agent Vault placeholders ONLY (zero real secrets on disk)
if [ ! -f "$HOME/.config/daytona/key" ]; then
  printf 'agent-vault:DAYTONA_API_KEY\n' > "$HOME/.config/daytona/key"
  chmod 600 "$HOME/.config/daytona/key"
fi
if [ ! -f "$HOME/.kaggle/access_token" ]; then
  printf 'agent-vault:KAGGLE_API_TOKEN\n' > "$HOME/.kaggle/access_token"
  chmod 600 "$HOME/.kaggle/access_token"
fi
cat > "$HOME/.config/colab-cli/vault-placeholder.json" <<'EOF'
{
  "auth_policy": "agent-vault-placeholder-only",
  "credential_ref": "agent-vault:COLAB_OAUTH_OR_ADC",
  "note": "Real OAuth2/ADC token is never copied from phone disk. Run `colab-safe whoami` or `gcloud auth application-default login` interactively on Daytona."
}
EOF
chmod 600 "$HOME/.config/colab-cli/vault-placeholder.json"

# 5b) Persist Colab profile env in BOTH shells idempotently (grep before append).
# Always use colab-safe on Daytona: raw `colab` bypasses the file keyring backend.
ensure_profile_line() {
  local file="$1" line="$2"
  touch "$file"
  if ! grep -Fxq -- "$line" "$file" 2>/dev/null; then
    printf '%s\n' "$line" >> "$file"
  fi
}
for profile in "$HOME/.bashrc" "$HOME/.zshrc"; do
  ensure_profile_line "$profile" 'export PYTHON_KEYRING_BACKEND=colab_file_keyring.LocalFileKeyring'
  ensure_profile_line "$profile" 'export COLAB_CLI_PUBLIC_API=0'
  ensure_profile_line "$profile" 'export GOOGLE_APPLICATION_CREDENTIALS="$HOME/.config/gcloud/application_default_credentials.json"'
  ensure_profile_line "$profile" 'alias colab="$HOME/.local/bin/colab-safe"'
done

# 6) Start or verify watchdog daemon (lightweight control loop; never stops Daytona)
if ! ( [ -f "$HOME/jarvis/state/watchdog.pid" ] && kill -0 "$(cat "$HOME/jarvis/state/watchdog.pid")" 2>/dev/null ); then
  nohup "$HOME/jarvis/bin/jarvis-ctl" watchdog --daemon --interval 60 > "$HOME/jarvis/logs/watchdog.log" 2>&1 &
  sleep 1
fi

"$HOME/jarvis/bin/jarvis-ctl" status
