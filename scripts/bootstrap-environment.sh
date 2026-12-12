#!/bin/bash
# Pellier Workshop - Stage 1: Environment Bootstrap
# Purpose: Get Code Editor + VS Code ready FAST, then signal CloudFormation
# Duration: ~8 minutes

set -euo pipefail

# ============================================================================
# PARAMETERS FROM ENVIRONMENT
# ============================================================================
CODE_EDITOR_PASSWORD="${CODE_EDITOR_PASSWORD:?CODE_EDITOR_PASSWORD must be supplied by the deployment}"
CODE_EDITOR_USER="${CODE_EDITOR_USER:-participant}"
HOME_FOLDER="${HOME_FOLDER:-/workshop}"
REPO_NAME="${REPO_NAME:-sample-pellier-agentic-search-apg}"
ORIGIN_VERIFY_TOKEN="${ORIGIN_VERIFY_TOKEN:-}"
PELLIER_PRIVATE_ORIGIN="${PELLIER_PRIVATE_ORIGIN:-false}"
CODE_EDITOR_BASE_PATH="${CODE_EDITOR_BASE_PATH:-/}"
CFN_WAIT_HANDLE="${CFN_WAIT_HANDLE:-}"
STAGE2_SCRIPT_URL="${STAGE2_SCRIPT_URL:-}"
ASSETS_BUCKET_NAME="${ASSETS_BUCKET_NAME:-}"
ASSETS_BUCKET_PREFIX="${ASSETS_BUCKET_PREFIX:-}"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log() { echo -e "${GREEN}[$(date +'%H:%M:%S')]${NC} $1"; }
warn() { echo -e "${YELLOW}[$(date +'%H:%M:%S')] WARNING:${NC} $1"; }
error() { echo -e "${RED}[$(date +'%H:%M:%S')] ERROR:${NC} $1"; exit 1; }

case "$PELLIER_PRIVATE_ORIGIN" in
    true)
        [ -n "$ORIGIN_VERIFY_TOKEN" ] || error "Private origin requires an origin verification token"
        [ "$CODE_EDITOR_BASE_PATH" = /editor ] || error "Private editor must use /editor"
        ;;
    false) ;;
    *) error "PELLIER_PRIVATE_ORIGIN must be true or false" ;;
esac

probe_editor_http() {
    local url="$1"
    shift
    # The token is required even for localhost. A 302 response confirms the
    # authenticated entry point without following a browser-cookie redirect.
    curl -s --max-time 5 -o /dev/null -w "%{http_code}" \
        --get --data-urlencode "tkn=$CODE_EDITOR_PASSWORD" \
        "$@" "$url" 2>/dev/null || true
}

log "=========================================="
log "Pellier Stage 1: Environment Bootstrap"
log "=========================================="
log "Assets Bucket: ${ASSETS_BUCKET_NAME:-<not set>}"
log "Assets Prefix: ${ASSETS_BUCKET_PREFIX:-<not set>}"

# ============================================================================
# STEP 1: ESSENTIAL SYSTEM PACKAGES (~2 min)
# ============================================================================

log "Installing essential system packages..."
dnf update -y -q
dnf install --skip-broken -y -q \
    curl \
    gnupg \
    whois \
    argon2 \
    unzip \
    nginx \
    openssl \
    jq \
    git \
    wget \
    gcc \
    gcc-c++ \
    make \
    postgresql18

log "✅ System packages installed"

# ----------------------------------------------------------------------------
# Node.js 24 LTS — the workshop and CI release runtime.
#
# The AgentCore CLI's minimum is Node 20, but that release reached end of support
# on 2026-04-30. Use the supported LTS major, verify the actual executable, and
# keep the editor available for diagnostics if package installation fails.
# Stage 2 and the governed health gate require Node 24 before declaring readiness.
#
# Node and TypeScript are pinned to the releases the 2026-11-02 test events installed.
# Claude Code 2.1.332 was npm's stable tag on 2026-12-12, replacing 2.1.316; it is not yet
# proven on a test event. Change one only as a tested upgrade, proven on a fresh test event;
# pellier/backend/tests/test_deployment_hardening_contract.py holds each pin.
NODE_RPM_VERSION="24.22.2"
NODE_RPM="nodejs-2:${NODE_RPM_VERSION}-1nodesource"
NODESOURCE_SETUP_SHA256="10ccdafc20e22a8f0dfb372959a7abdf0c579b3480ed58dc7c9aa71c2f28b210"
TYPESCRIPT_VERSION="5.9.3"
CLAUDE_CODE_VERSION="2.1.332"
log "Installing Node.js ${NODE_RPM_VERSION}..."

# Why this is more than "dnf install nodejs":
#   On a fresh AL2023 box the distro `nodejs` (18) is often ALREADY installed
#   (it satisfies build deps). In that state, adding the NodeSource repo and
#   running `dnf install nodejs` is a NO-OP — dnf sees nodejs as already
#   present and exits 0 WITHOUT upgrading to 24. The previous logic trusted
#   that exit 0 and left the box on Node 18 (observed on a fresh-account run:
#   `node --version` → v18.20.8, every `agentcore` command silently empty).
#   Fix: (1) remove the distro nodejs first so NodeSource's package is the
#   only candidate, (2) verify success by the ACTUAL major version, never by
#   dnf's exit code.
_node_major() { node --version 2>/dev/null | sed 's/^v//' | cut -d. -f1; }
_node_setup="$(mktemp)"
_node24_ok=false
for attempt in 1 2; do
    # Drop any distro Node (18) so the NodeSource module installs clean rather
    # than being short-circuited as "already satisfied". Non-fatal if absent.
    dnf remove -y -q nodejs npm >/dev/null 2>&1 || true
    if curl -fsSL --retry 3 https://rpm.nodesource.com/setup_24.x -o "$_node_setup"; then
        _setup_sha="$(sha256sum "$_node_setup" | cut -d' ' -f1)"
        if [ "$_setup_sha" != "$NODESOURCE_SETUP_SHA256" ]; then
            warn "NodeSource's setup_24.x changed (sha256 $_setup_sha); running it anyway, and the Node pin still chooses the release."
        fi
        if bash "$_node_setup" >/dev/null 2>&1; then
            # --allowerasing lets NodeSource's package replace lingering distro bits. If
            # the pinned build is unavailable, the newest 24.x keeps the event running.
            dnf install -y -q --allowerasing "$NODE_RPM" >/dev/null 2>&1 \
                || dnf install -y -q --allowerasing nodejs >/dev/null 2>&1 || true
        fi
    fi
    _maj="$(_node_major)"
    if echo "$_maj" | grep -qE '^[0-9]+$' && [ "$_maj" -eq 24 ]; then
        _node24_ok=true
        break
    fi
    warn "Node 24 not active after attempt $attempt (node=$(node --version 2>/dev/null || echo none)); retrying..."
    sleep 3
done
rm -f "$_node_setup"

# The workshop coach (Claude Code, installed below once Node works) runs in auto mode, where
# Claude Code's own check approves tool calls. That check runs a command the participant asks
# for, so the ask rules keep the participant's approval in front of every workshop command:
# sends, checks, the provided installs, catch-ups, resets, deploys and SQL files. The deny
# rules hold the coach's limits: no Git, sudo or package installs; no reading credentials,
# solutions/ or takeaway/; no editing tests, dependencies or CI. Bash rules match command
# text, so a script that opens a file itself is outside them, as Claude Code's documentation
# says. A project settings file cannot turn auto mode on, and one in the participant's home
# could be loosened by the participant or by Claude itself, so these live in managed
# settings: root-owned, read-only to the participant, and above every other settings file.
# They are written before Node and the CLI, so any later install of the CLI starts with
# them, and the CLI is not installed at all when they could not be written.
# They also hold the coach to the two models event accounts are approved for. Left alone,
# /model offers Fable 5.2, which an event account refuses with a 403, and a Haiku row that
# runs Sonnet. modelPicker lists only Sonnet 5.5 and Opus 5.5 (Claude Code adds Default,
# which is Opus 5.5), and availableModels refuses any other model asked for by name. The
# Opus row is the opus alias, so it follows ANTHROPIC_DEFAULT_OPUS_MODEL, which the model
# preflight moves to Sonnet 5.5 on an account denied Opus.
_coach_rules=false
if install -d -o root -g root -m 0755 /etc/claude-code && _managed_settings=$(mktemp); then
    cat > "$_managed_settings" << 'MANAGEDEOF'
{
  "availableModels": ["sonnet", "opus"],
  "modelPicker": {
    "replaceBuiltInOptions": true,
    "options": [
      {
        "model": "global.anthropic.claude-sonnet-5-5",
        "label": "Sonnet 5.5",
        "description": "The coach's model for this workshop"
      },
      {
        "model": "opus",
        "label": "Opus 5.5",
        "description": "For harder questions, and slower"
      }
    ]
  },
  "permissions": {
    "defaultMode": "auto",
    "ask": [
      "Bash(uv *)",
      "Bash(uvx *)",
      "Bash(bash *)",
      "Bash(sh *)",
      "Bash(scripts/*)",
      "Bash(./scripts/*)",
      "Bash(python *)",
      "Bash(python3 *)",
      "Bash(python3.14 *)",
      "Bash(psql *)",
      "Bash(npx *)",
      "Bash(npm *)",
      "Bash(agentcore *)",
      "Bash(aws *)"
    ],
    "deny": [
      "Bash(git)",
      "Bash(git *)",
      "Bash(sudo *)",
      "Bash(dnf *)",
      "Bash(yum *)",
      "Bash(pip install *)",
      "Bash(pip3 install *)",
      "Bash(python -m pip install *)",
      "Bash(python3 -m pip install *)",
      "Bash(python3.14 -m pip install *)",
      "Bash(pipx *)",
      "Bash(uv pip install *)",
      "Bash(uv add *)",
      "Bash(uv tool install *)",
      "Bash(npm install)",
      "Bash(npm install *)",
      "Bash(npm i *)",
      "Bash(npm ci)",
      "Bash(npm ci *)",
      "Bash(*.env*)",
      "Bash(*.pgpass*)",
      "Bash(env)",
      "Bash(printenv)",
      "Bash(printenv *)",
      "Bash(*PASSWORD*)",
      "Bash(*DATABASE_URL*)",
      "Bash(*solutions*)",
      "Bash(*/solution/*)",
      "Bash(*takeaway*)",
      "Read(**/.env)",
      "Read(**/.env.*)",
      "Read(**/.pgpass)",
      "Read(~/.aws/**)",
      "Read(**/solutions/**)",
      "Read(**/labs/*/solution/**)",
      "Read(**/takeaway/**)",
      "Edit(**/tests/**)",
      "Edit(**/*.test.*)",
      "Edit(**/package.json)",
      "Edit(**/package-lock.json)",
      "Edit(**/requirements*)",
      "Edit(**/uv.lock)",
      "Edit(**/pyproject.toml)",
      "Edit(**/.github/**)",
      "Edit(**/.env)",
      "Edit(**/.env.*)",
      "Edit(**/solutions/**)",
      "Edit(**/takeaway/**)"
    ]
  }
}
MANAGEDEOF
    if python3 -c 'import json, sys; s = json.load(open(sys.argv[1])); p = s["permissions"]; sys.exit(not (p["defaultMode"] == "auto" and p["ask"] and p["deny"] and s["availableModels"] and s["modelPicker"]["options"]))' "$_managed_settings" \
        && install -o root -g root -m 0644 "$_managed_settings" /etc/claude-code/managed-settings.json; then
        _coach_rules=true
        log "✅ Claude Code managed settings: auto mode, the coach's ask and deny rules, and only Sonnet 5.5 and Opus 5.5 in /model (/etc/claude-code/managed-settings.json)"
    else
        warn "Claude Code managed settings could not be checked or written, so the coach is not installed below."
    fi
    rm -f "$_managed_settings"
else
    warn "Could not prepare /etc/claude-code for the coach's managed settings, so the coach is not installed below."
fi

if [ "$_node24_ok" = true ]; then
    _node_version="$(node --version 2>/dev/null)"
    if [ "$_node_version" = "v${NODE_RPM_VERSION}" ]; then
        log "✅ Node.js installed: $_node_version, the pinned release ($(readlink -f /usr/bin/node 2>/dev/null))"
    else
        warn "Node.js $_node_version installed, not the pinned v${NODE_RPM_VERSION}; no test event ran it. Recover: 'sudo dnf install -y --allowerasing $NODE_RPM'."
    fi

    # TypeScript compiler (tsc), global. The @aws/agentcore CLI is itself a
    # TypeScript/Node tool, and its `deploy` build step shells out to `tsc`
    # (`sh: line 1: tsc: command not found` aborts the Runtime deploy on a box
    # that only has Node). AL2023 doesn't preinstall it. Our agent is Python,
    # but the CLI's own build needs tsc regardless. Pinned exactly to avoid a
    # surprise tsc behavior change. Non-fatal: only the managed-Runtime deploy
    # needs it; Pellier + frontend build don't.
    if command -v npm >/dev/null 2>&1; then
        log "Installing TypeScript compiler globally (tsc – required by @aws/agentcore deploy)..."
        # Global installs run under umask 022: the worker's private umask 077
        # left /usr/lib/node_modules/<pkg> root-only (0700), so the
        # participant could not run anything npm installed here.
        if (umask 022; npm install -g "typescript@${TYPESCRIPT_VERSION}" >/dev/null 2>&1); then
            # The CLI's deploy build runs `sh -c tsc` as the PARTICIPANT user
            # (provisioning is `sudo -u $CODE_EDITOR_USER`). npm's global prefix
            # may not be on that user's PATH, so symlink tsc into /usr/bin
            # (always on PATH) rather than trust the prefix location – same
            # defensive pattern as the aws-v2 symlink above.
            _tsc_bin="$(command -v tsc 2>/dev/null || true)"
            if [ -n "$_tsc_bin" ] && [ "$_tsc_bin" != "/usr/bin/tsc" ]; then
                ln -sf "$_tsc_bin" /usr/bin/tsc 2>/dev/null || true
            fi
            log "✅ tsc installed: $(tsc --version 2>/dev/null || echo 'version check skipped') ($(command -v tsc 2>/dev/null))"
        else
            warn "Global typescript install failed – @aws/agentcore deploy may fail with 'tsc: command not found'. Recover: 'sudo npm install -g typescript@${TYPESCRIPT_VERSION}' then re-run scripts/deploy/deploy_all.sh."
        fi

        # Claude Code CLI for coaching and troubleshooting in all four labs.
        # It runs entirely against Bedrock via the box's instance
        # role (CLAUDE_CODE_USE_BEDROCK=1 + ANTHROPIC_MODEL are exported in the
        # participant .bashrc by bootstrap-labs), so there is NO per-participant
        # login — the same ambient-credential model the rest of the lab uses.
        # Participants can still follow the guide and run its checks without the coach.
        # Claude Sonnet 5.5, the model ANTHROPIC_MODEL pins for this lane, needs
        # Claude Code 2.1.280 or newer, so a pin older than that refuses the model.
        # The participant shell disables the auto-updater (bootstrap-labs.sh), so
        # the box keeps this release, and the log below records it.
        if [ "$_coach_rules" != true ]; then
            warn "Claude Code CLI not installed: /etc/claude-code/managed-settings.json was not written, and without it the coach would start in auto mode with no approval rules. Participants can follow the guide without the coach; show this line to a facilitator."
        else
            log "Installing Claude Code ${CLAUDE_CODE_VERSION} for the workshop coding coach..."
            if (umask 022; npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" >/dev/null 2>&1); then
                # Same /usr/bin symlink defense as tsc above: the CLI runs as the
                # PARTICIPANT user, whose PATH may not include npm's global prefix.
                # Link npm's own binary: `command -v claude` can be this link itself.
                _claude_bin="$(npm prefix -g 2>/dev/null)/bin/claude"
                if [ -x "$_claude_bin" ] && [ "$_claude_bin" != "/usr/bin/claude" ]; then
                    ln -sf "$_claude_bin" /usr/bin/claude 2>/dev/null || true
                fi
                # Check as the participant, who runs it: a root-only install
                # passed a root check while the coaching track had no CLI.
                if _claude_version="$(runuser -u "$CODE_EDITOR_USER" -- claude --version 2>/dev/null)"; then
                    log "✅ Claude Code CLI installed: ${_claude_version} ($(command -v claude 2>/dev/null)), runs as $CODE_EDITOR_USER"
                else
                    warn "Claude Code CLI installed but $CODE_EDITOR_USER cannot run it. Recover: 'sudo chmod -R a+rX /usr/lib/node_modules/@anthropic-ai'."
                fi
            else
                warn "Claude Code CLI install failed - participants can follow the guide and ask a facilitator for help. Recover: 'sudo npm install -g @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}'."
            fi
        fi
    fi
else
    # Preserve a diagnostic Node executable if possible. A fallback is not a
    # supported release runtime; Stage 2 and the health gate still refuse it.
    if ! command -v node >/dev/null 2>&1; then
        dnf install --skip-broken -y -q nodejs >/dev/null 2>&1 || true
    fi
    warn "Node 24 install failed after retries — node is $(node --version 2>/dev/null || echo 'none'). Governed readiness cannot pass. Recover: 'sudo dnf remove -y nodejs && curl -fsSL https://rpm.nodesource.com/setup_24.x | sudo bash - && sudo dnf install -y --allowerasing $NODE_RPM' then re-run bootstrap-labs.sh."
fi

# ----------------------------------------------------------------------------
# Python 3.14 — the single supported interpreter for this workshop.
#
# AL2023 owns /usr/bin/python3 and its Python 3.9 packages (cloud-init, dnf,
# and other OS tools). Never repoint that interpreter. Workshop commands use
# the versioned binary; only workshop/editor shells receive the private aliases.
# ----------------------------------------------------------------------------
log "Installing Python 3.14..."
PY_VER="3.14"
if ! dnf install --skip-broken -y -q \
    "python${PY_VER}" \
    "python${PY_VER}-pip" \
    "python${PY_VER}-setuptools" \
    "python${PY_VER}-devel" \
    "python${PY_VER}-wheel" \
    "python${PY_VER}-tkinter" 2>/dev/null \
    || ! command -v "python${PY_VER}" >/dev/null 2>&1; then
    error "Python ${PY_VER} could not be installed — backend cannot start"
fi
log "✅ Python ${PY_VER} installed"

# ============================================================================
# STEP 2: AWS CLI V2 (~1 min)
# ============================================================================

log "Installing AWS CLI v2..."
# A reboot can interrupt extraction. Each attempt owns a fresh directory so
# unzip never prompts about leftovers and cleanup cannot remove another run.
(
    # The worker uses 077 for secrets. This public executable bundle must also
    # run as the participant; keep its installer mask local to this subshell.
    umask 022
    AWS_CLI_STAGING="$(mktemp -d /tmp/pellier-aws-cli.XXXXXXXX)"
    trap 'rm -rf -- "$AWS_CLI_STAGING"' EXIT
    cd "$AWS_CLI_STAGING"
    if [ "$(uname -m)" = "aarch64" ]; then
        curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip" -o "awscliv2.zip"
    else
        curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o "awscliv2.zip"
    fi
    unzip -q awscliv2.zip
    ./aws/install --update --bin-dir /usr/local/bin --install-dir /usr/local/aws-cli
    # Repair a previous interrupted/restricted installation as well as new files.
    chmod -R a+rX /usr/local/aws-cli
)

# AL2023 also ships a Python-based AWS CLI v1. The self-contained v2 bundle
# must win on the provisioning PATH, independently of either Python runtime.
if [ -x /usr/local/bin/aws ]; then
    ln -sf /usr/local/bin/aws /usr/bin/aws
    ln -sf /usr/local/bin/aws_completer /usr/bin/aws_completer 2>/dev/null || true
fi

# BEGIN WORKSHOP PYTHON ISOLATION
# Only this root-owned private directory gets aliases. OS absolute shebangs
# continue to resolve /usr/bin/python3 to the distribution's interpreter.
/usr/bin/python3.14 -c 'import sys; assert sys.version_info[:2] == (3, 14)'
install -d -m 0755 /opt/pellier/bin
ln -sfn /usr/bin/python3.14 /opt/pellier/bin/python3
ln -sfn /usr/bin/python3.14 /opt/pellier/bin/python
export PATH="/opt/pellier/bin:$PATH"
log "✅ Workshop Python ${PY_VER} configured; system Python preserved"
# END WORKSHOP PYTHON ISOLATION

# Verify the independent AWS CLI v2 executable.
_aws_ver="$(aws --version 2>&1 || true)"
if echo "$_aws_ver" | grep -q 'aws-cli/2'; then
    log "✅ AWS CLI v2 active: $_aws_ver"
else
    warn "AWS CLI is NOT v2 (got: ${_aws_ver:-no output}). AgentCore provisioning shells out to 'aws' and will fail. Recover: 'sudo ln -sf /usr/local/bin/aws /usr/bin/aws' then re-run scripts/deploy/deploy_all.sh."
fi

# ============================================================================
# STEP 3: USER SETUP (~10 sec)
# ============================================================================

log "Setting up user: $CODE_EDITOR_USER"
if ! id "$CODE_EDITOR_USER" &>/dev/null; then
    adduser -c '' "$CODE_EDITOR_USER"
    echo "$CODE_EDITOR_USER:$CODE_EDITOR_PASSWORD" | chpasswd
    usermod -aG wheel "$CODE_EDITOR_USER"
    # Uncomment NOPASSWD wheel line so workshop user can sudo without password.
    # Amazon Linux /etc/sudoers has two wheel lines; we want only the NOPASSWD one.
    sed -i 's/^# %wheel\tALL=(ALL)\tNOPASSWD: ALL/%wheel\tALL=(ALL)\tNOPASSWD: ALL/' /etc/sudoers
    sed -i 's/^# %wheel ALL=(ALL) NOPASSWD: ALL/%wheel ALL=(ALL) NOPASSWD: ALL/' /etc/sudoers
    log "✅ User created"
else
    log "✅ User already exists"
fi

# Create workspace
mkdir -p "$HOME_FOLDER"
chown -R "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$HOME_FOLDER"

# ============================================================================
# STEP 4: CODE EDITOR INSTALLATION (~1 min)
# ============================================================================

log "Installing Code Editor..."
export CodeEditorUser="$CODE_EDITOR_USER"
# Code Editor: the release in scripts/code-editor-release.env, from the vendor's download
# (plan A) or the workshop assets' copy (plan B), each checked against its sha256. Plan C,
# the vendor's latest release, keeps the event running and is reported, never silent.
[ "$(uname -m)" = "aarch64" ] \
    || error "Code Editor is pinned to its arm64 build; this box is $(uname -m)"
export ASSETS_BUCKET_NAME ASSETS_BUCKET_PREFIX
# The vendor installer downloads its archive as root and extracts it as the
# workshop user. Keep the worker's private default umask everywhere else, but
# allow the installer archive to be read during that delegated extraction.
umask 022
# The script prints only its plan on stdout; everything else goes to the log on stderr.
CODE_EDITOR_PLAN="$(bash "$HOME_FOLDER/$REPO_NAME/scripts/install_code_editor.sh")" \
    || error "Code Editor did not install; see the install_code_editor lines above"
umask 077
case "$CODE_EDITOR_PLAN" in
    "pinned download"|"assets copy") log "✅ Code Editor installed from the $CODE_EDITOR_PLAN" ;;
    *) warn "Code Editor is the vendor's $CODE_EDITOR_PLAN, not the tested release" ;;
esac

# Find Code Editor binary
if [ -f "/home/$CODE_EDITOR_USER/.local/bin/code-editor-server" ]; then
    CODE_EDITOR_CMD="/home/$CODE_EDITOR_USER/.local/bin/code-editor-server"
    log "✅ Code Editor installed at: $CODE_EDITOR_CMD"
else
    error "Code Editor binary not found"
fi

# Configure authentication token
log "Configuring authentication token..."
sudo -u "$CODE_EDITOR_USER" mkdir -p "/home/$CODE_EDITOR_USER/.code-editor-server/data"
echo -n "$CODE_EDITOR_PASSWORD" > "/home/$CODE_EDITOR_USER/.code-editor-server/data/token"
chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "/home/$CODE_EDITOR_USER/.code-editor-server/data/token"
chmod 600 "/home/$CODE_EDITOR_USER/.code-editor-server/data/token"
log "✅ Token configured"

# ============================================================================
# STEP 5: NGINX CONFIGURATION (~10 sec)
# ============================================================================

log "Configuring Nginx..."
mkdir -p /etc/nginx/conf.d
# Own the complete workshop server configuration. A distribution-provided
# default virtual host must not bypass this proxy or its origin-token guard.
cat > /etc/nginx/nginx.conf << 'EOF'
user nginx;
worker_processes auto;
error_log /var/log/nginx/error.log warn;
pid /run/nginx.pid;
events { worker_connections 1024; }
http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    sendfile on;
    keepalive_timeout 65;
    # A shopper session and Nadia's staff session in one browser send about 8.3 KB of
    # cookies, over the default 8 KB line: nginx then answers every page with 400.
    large_client_header_buffers 4 32k;
    access_log /var/log/nginx/access.log;
    include /etc/nginx/conf.d/code-editor.conf;
}
EOF
cat > /etc/nginx/conf.d/code-editor.conf << 'EOF'
map $http_x_forwarded_proto $pellier_forwarded_proto {
    default $http_x_forwarded_proto;
    "" $scheme;
}

server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    proxy_http_version 1.1;
    # Cognito returns multiple session cookies in one response.
    proxy_buffer_size 32k;
    proxy_buffers 8 32k;
    proxy_busy_buffers_size 64k;
    # __PELLIER_ORIGIN_VERIFY__
    
    # Pellier (single-process): FastAPI on :8000 serves BOTH
    # /api/* AND the built SPA (/, /operator, /storyboard, /product/*,
    # /assets/*, /fonts/*). Code-server's /ports/<n>/* reverse proxy
    # (or the standalone /app/ alias below) routes the whole app
    # there.
    #
    # SSE-critical: proxy_buffering off + proxy_read_timeout 300 so
    # streaming tokens reach the browser as they arrive. gzip off at
    # the nginx layer so content_delta events aren't collapsed into
    # a single post-compressed chunk.
    location /api/ {
        proxy_pass http://127.0.0.1:8000/api/;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $pellier_forwarded_proto;
        proxy_buffering off;
        proxy_read_timeout 300;
        gzip off;
    }

    # /app/ shortcut for browsers that don't go through
    # code-server's built-in /ports/<n>/* proxy. Forwards to the
    # same FastAPI origin that /api/ hits — one process, one port.
    location /app/ {
        proxy_pass http://127.0.0.1:8000/;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $pellier_forwarded_proto;
        proxy_buffering off;
        proxy_read_timeout 300;
        gzip off;
    }

    # /ports/8000/* – the canonical participant URL. It matches the baked
    # SPA base path (VITE_BASE_PATH=/ports/8000/) and the template's Pellier
    # URL outputs. Serve it DIRECTLY here (nginx then FastAPI),
    # bypassing code-server's port-forward proxy.
    #
    # WHY this block exists: code-server only forwards a port that has been
    # REGISTERED in an authenticated, live IDE session. A cold or incognito
    # hit to /ports/8000/ has no such registration, so when it falls to the
    # catch-all `location /` (which proxies to code-server :8080) code-server
    # rejects it with HTTP 400 ("This page isn't working"). That made the
    # storefront reachable only from inside an open, authenticated IDE tab –
    # fragile, and the first thing a participant trips on. Owning the prefix
    # here makes the storefront and the Operator load token-free in any browser, with
    # no dependency on the IDE. Trailing slashes on both location and
    # proxy_pass strip the prefix: /ports/8000/assets/x serves /assets/x,
    # /ports/8000/api/... serves /api/... (SSE-safe: buffering + gzip off).
    location /ports/8000/ {
        proxy_pass http://127.0.0.1:8000/;
        # Auth routes scope CSRF and OAuth cookies to /api/auth internally.
        # Browsers need that scope beneath the externally visible app prefix.
        proxy_cookie_path /api/auth /ports/8000/api/auth;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $pellier_forwarded_proto;
        proxy_buffering off;
        proxy_read_timeout 300;
        gzip off;
    }

    # Frontend/IDE proxy (Code Editor)
    location / {
        # Code Editor 1.101.2 puts --server-base-path into its
        # vscode-remote-resource URLs twice (/editor/editor/...). Those 404
        # without this rewrite, so the built-in Dark Modern theme, file icons
        # and grammars never load and the editor falls back to a light theme.
        rewrite ^/editor(/editor/.*)$ $1 break;
        # __PELLIER_EDITOR_COOKIE_FLAGS__
        proxy_pass http://127.0.0.1:8080/;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection upgrade;
        proxy_set_header Accept-Encoding gzip;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $pellier_forwarded_proto;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_read_timeout 86400;
    }
}
EOF

if [ -n "$ORIGIN_VERIFY_TOKEN" ]; then
    sed -i "s|# __PELLIER_ORIGIN_VERIFY__|if (\\\$http_x_pellier_origin_verify != \"$ORIGIN_VERIFY_TOKEN\") { return 403; }|" \
        /etc/nginx/conf.d/code-editor.conf
else
    sed -i '/# __PELLIER_ORIGIN_VERIFY__/d' /etc/nginx/conf.d/code-editor.conf
fi

if [ "$PELLIER_PRIVATE_ORIGIN" = "true" ]; then
    # CloudFront terminates viewer HTTPS. The VPC origin uses private HTTP,
    # matching Mosaic; nginx still requires a separate origin credential.
    # CloudFront removes X-Forwarded-Proto. Its viewer policy redirects HTTP
    # to HTTPS, so the private origin must supply that public scheme itself.
    # Falling back to $scheme here produces an unregistered http OAuth callback.
    # shellcheck disable=SC2016 # Match the literal nginx variable.
    sed -i 's|proxy_set_header X-Forwarded-Proto $pellier_forwarded_proto;|proxy_set_header X-Forwarded-Proto https;|g' /etc/nginx/conf.d/code-editor.conf
    sed -i '/server_name _;/a\
    access_log off;\
    add_header Referrer-Policy no-referrer always;' /etc/nginx/conf.d/code-editor.conf
    # Preserve /editor for Code OSS; the app prefix is stripped independently.
    sed -i 's|location / {|location /editor/ {|; s|proxy_pass http://127.0.0.1:8080/;|proxy_pass http://127.0.0.1:8080;|' /etc/nginx/conf.d/code-editor.conf
    # Code OSS reads vscode-tkn in the browser to authenticate its remote
    # connection, so HttpOnly would break the editor. Viewer access is HTTPS.
    sed -i 's|# __PELLIER_EDITOR_COOKIE_FLAGS__|proxy_cookie_flags vscode-tkn secure samesite=lax;|' /etc/nginx/conf.d/code-editor.conf
fi

nginx -t
systemctl enable nginx
systemctl start nginx
log "✅ Nginx configured and running"

# ============================================================================
# STEP 6: CODE EDITOR SERVICE (~10 sec)
# ============================================================================

log "Creating Code Editor systemd service..."

# Stop and disable the installer's default service
if systemctl is-active --quiet "code-editor@$CODE_EDITOR_USER"; then
    log "Stopping installer's default Code Editor service..."
    systemctl stop "code-editor@$CODE_EDITOR_USER" || true
    systemctl disable "code-editor@$CODE_EDITOR_USER" || true
    sleep 2
fi

# Remove any cached token from installer
rm -rf "/home/$CODE_EDITOR_USER/.code-editor-server" 2>/dev/null || true

# Get AWS region from the environment, else from EC2 metadata.
#
# IMDSv2, token first. The unauthenticated v1 GET this replaced returns 401 on an
# instance configured with HttpTokens=required, and the `|| echo 'us-east-1'` fallback
# then hides that behind a plausible-looking default. A workshop in any other region
# would have been configured for the wrong one with nothing in the log to say so.
imds_region() {
    local token
    token="$(curl -sS --max-time 5 -X PUT \
        'http://169.254.169.254/latest/api/token' \
        -H 'X-aws-ec2-metadata-token-ttl-seconds: 300' 2>/dev/null)" || return 1
    [ -n "$token" ] || return 1
    curl -sS --max-time 5 \
        -H "X-aws-ec2-metadata-token: $token" \
        'http://169.254.169.254/latest/meta-data/placement/region' 2>/dev/null
}

if [ -z "${AWS_REGION:-}" ]; then
    AWS_REGION="$(imds_region || true)"
    if [ -z "$AWS_REGION" ]; then
        warn "Could not read the region from IMDSv2; defaulting to us-east-1"
        AWS_REGION="us-east-1"
    fi
fi
log "AWS Region: $AWS_REGION"

# ----------------------------------------------------------------------------
# CDK bootstrap (required by @aws/agentcore 0.29.0 `deploy`).
#
# `agentcore deploy` synthesizes a CloudFormation stack and deploys it via the
# CDK toolkit. CDK requires the account/region to be "bootstrapped" first — a
# one-time CDKToolkit stack that provisions the assets S3 bucket, the
# cdk-hnb659fds-* execution roles, and the SSM version parameter the deploy
# reads. Without it, `agentcore deploy` fails on the missing toolkit. This is
# idempotent (re-running is a no-op if already bootstrapped), runs as root in
# UserData with the instance-profile credentials, and is best-effort: a failure
# is logged but does not abort the box (the AgentCore provisioning step later
# surfaces it via the health gate). Uses Node 24 LTS (installed above).
# ----------------------------------------------------------------------------
log "Bootstrapping CDK for AgentCore Runtime deploy (region $AWS_REGION)..."
CDK_ACCOUNT="$(aws sts get-caller-identity --query Account --output text 2>/dev/null || echo '')"
if [ -n "$CDK_ACCOUNT" ]; then
if env AWS_REGION="$AWS_REGION" AWS_DEFAULT_REGION="$AWS_REGION" \
    npx -y aws-cdk@2.1126.0 bootstrap "aws://${CDK_ACCOUNT}/$AWS_REGION" >/dev/null 2>&1; then
        log "✅ CDK bootstrapped for aws://${CDK_ACCOUNT}/${AWS_REGION}"
    else
        warn "CDK bootstrap failed — @aws/agentcore Runtime deploy may fail until 'npx aws-cdk@2.1126.0 bootstrap' succeeds for aws://${CDK_ACCOUNT}/${AWS_REGION}"
    fi
else
    warn "Could not resolve account id (sts get-caller-identity) — skipping CDK bootstrap; AgentCore Runtime deploy will need it run manually"
fi

# Folder settings for the source root of Pellier.code-workspace. The
# configurator then merges the workspace defaults into this file, writes the
# folderOpen terminal task beside it, and validates every lab link (repairing
# ZIP-materialized links) before the editor starts. A folderOpen task only
# fires from the .vscode/ of a folder the editor opens, so both files live in
# the repository, not in $HOME_FOLDER. The task also needs
# "task.allowAutomaticTasks": "on", or the editor prompts instead of running it.
REPO_VSCODE="$HOME_FOLDER/$REPO_NAME/.vscode"
sudo -u "$CODE_EDITOR_USER" mkdir -p "$REPO_VSCODE"
cat > "$REPO_VSCODE/settings.json" << 'WORKSPACE_SETTINGS'
{
    "workbench.colorTheme": "Default Dark Modern",
    "editor.fontSize": 16,
    "terminal.integrated.fontSize": 18,
    "window.zoomLevel": 1,
    "python.defaultInterpreterPath": "/usr/bin/python3.14",
    "python.analysis.typeCheckingMode": "off",
    "task.autoDetect": "on",
    "task.allowAutomaticTasks": "on",
    "task.problemMatchers.neverPrompt": true,
    "explorer.autoReveal": true,
    "explorer.expandSingleFolderWorkspaces": true,
    "editor.stickyScroll.enabled": false
}
WORKSPACE_SETTINGS
chown -R "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_VSCODE"
sudo -u "$CODE_EDITOR_USER" python3.14 "$HOME_FOLDER/$REPO_NAME/scripts/configure_participant_workspace.py" --repo "$HOME_FOLDER/$REPO_NAME"
log "✅ Workspace links, folder settings and terminal task configured"

# Code Editor's workbench can stall on first load of a multi-root workspace: an empty
# Explorer and no terminal until a reload. The script explains the race and its patch.
for workbench in "/home/$CODE_EDITOR_USER"/.local/lib/code-editor-*/dist/out/vs/code/browser/workbench/workbench.js; do
    [ -f "$workbench" ] || { warn "Code Editor workbench not found to patch: $workbench"; continue; }
    patched="$(sudo -u "$CODE_EDITOR_USER" python3.14 "$HOME_FOLDER/$REPO_NAME/scripts/patch_code_editor_workspace_race.py" "$workbench")" \
        || error "Could not patch Code Editor's workbench: $workbench"
    case "$patched" in
        *": unrecognised"*) warn "$patched. A first load may stall until the participant reloads." ;;
        *) log "✅ $patched" ;;
    esac
done

cat > /etc/systemd/system/code-editor@.service << EOF
[Unit]
Description=AWS Code Editor Server
After=network.target

[Service]
Type=simple
User=%i
Group=%i
WorkingDirectory=$HOME_FOLDER
Environment=PATH=/opt/pellier/bin:/usr/local/bin:/usr/bin:/bin:/home/$CODE_EDITOR_USER/.local/bin
Environment=HOME=/home/$CODE_EDITOR_USER
Environment=AWS_REGION=$AWS_REGION
Environment=AWS_DEFAULT_REGION=$AWS_REGION
ExecStart=$CODE_EDITOR_CMD --accept-server-license-terms --host 127.0.0.1 --port 8080 --server-base-path $CODE_EDITOR_BASE_PATH --default-workspace $HOME_FOLDER/$REPO_NAME/Pellier.code-workspace --connection-token $CODE_EDITOR_PASSWORD
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# Create token file BEFORE enabling/starting service
systemctl daemon-reload
systemctl enable "code-editor@$CODE_EDITOR_USER"
systemctl start "code-editor@$CODE_EDITOR_USER"
log "✅ Code Editor service started"

# ============================================================================
# STEP 7: WAIT FOR CODE EDITOR TO FULLY START
# ============================================================================

log "Waiting for Code Editor to initialize..."
sleep 15

MAX_RETRIES=30
RETRY_COUNT=0
CODE_EDITOR_READY=false

while [ $RETRY_COUNT -lt $MAX_RETRIES ]; do
    HTTP_CODE=$(probe_editor_http "http://127.0.0.1:8080${CODE_EDITOR_BASE_PATH%/}/")
    
    if [ "$HTTP_CODE" = "302" ] || [ "$HTTP_CODE" = "200" ]; then
        log "✅ Code Editor is responding (HTTP $HTTP_CODE)"
        CODE_EDITOR_READY=true
        break
    fi
    RETRY_COUNT=$((RETRY_COUNT + 1))
    log "Waiting for authenticated Code Editor... ($RETRY_COUNT/$MAX_RETRIES) [HTTP: $HTTP_CODE]"
    sleep 2
done

if [ "$CODE_EDITOR_READY" = "false" ]; then
    error "Code Editor did not pass its authenticated HTTP check"
fi

# ============================================================================
# STEP 8: VS CODE EXTENSIONS (~3 min)
# ============================================================================

log "Installing VS Code extensions..."

install_extension() {
    local EXT_ID=$1
    local EXT_NAME=$2
    local EXT_VERSION=$3
    local installed_extensions installed_version
    
    log "Installing extension: $EXT_NAME ($EXT_ID@$EXT_VERSION)..."
    
    if [ -f "$CODE_EDITOR_CMD" ]; then
        sudo -u "$CODE_EDITOR_USER" "$CODE_EDITOR_CMD" --install-extension "$EXT_ID@$EXT_VERSION" --force 2>&1 || true

        # The installer can return success even when a registry lookup fails.
        # Verify this exact extension at this exact version, including on reentry,
        # instead of matching an earlier extension's success message in a shared log.
        if installed_extensions="$(sudo -u "$CODE_EDITOR_USER" "$CODE_EDITOR_CMD" --list-extensions --show-versions 2>/dev/null)" &&
            installed_version="$(awk -F@ -v id="$EXT_ID" -v version="$EXT_VERSION" 'tolower($1) == tolower(id) && NF == 2 && $2 == version {print; exit}' <<< "$installed_extensions")" &&
            [ -n "$installed_version" ]; then
            log "  ✅ $EXT_NAME ($installed_version)"
            return 0
        fi
    fi
    
    warn "  ⚠️  $EXT_NAME $EXT_VERSION is not installed; cannot mark editor setup complete"
    return 1
}

# Install essential extensions for the hands-on workshop.
# No Jupyter — there are no notebooks in the lab content.
# No Amazon Q extension - it is not used by the participant path.
# No AWS Toolkit extension — it is the source of the Amazon Q "end-of-support",
# "Dismiss", and "Sign-In" first-run pop-ups participants had to clear, and no
# lab step opens the AWS Explorer panel (every "sign in" in the content refers
# to pellier-token.sh / the storefront, never the Toolkit UI). Leaving it
# uninstalled removes the pop-ups at the source; the amazonQ.*/aws.suppressPrompts
# settings below are kept as defense-in-depth in case it's ever re-enabled.
# Each extension is one exact release: the versions the 2026-11-18 event installed and
# walked. Python and its debugger each depend on the other. Installed one at a time, the
# first pulls the registry's newest release of the other, and the second install leaves
# that release behind as an obsolete folder with an update badge (the 2026-11-21 event).
# One call that names both pins fetches neither. The two lines after it verify each pin.
install_python_pair() {
    [ -f "$CODE_EDITOR_CMD" ] || return 0
    log "Installing Python and its debugger in one call..."
    sudo -u "$CODE_EDITOR_USER" "$CODE_EDITOR_CMD" \
        --install-extension "ms-python.debugpy@2026.6.0" \
        --install-extension "ms-python.python@2026.4.0" --force 2>&1 || true
}
install_python_pair
install_extension ms-python.debugpy "Python Debugger" 2026.6.0
install_extension ms-python.python "Python" 2026.4.0
# Pylance is not distributed by Open VSX, the Code Editor's registry.
# Pyright supplies Python language support in this editor distribution.
install_extension ms-pyright.pyright "Pyright" 1.1.402
install_extension dbaeumer.vscode-eslint "ESLint" 3.0.34
install_extension esbenp.prettier-vscode "Prettier" 12.4.0
install_extension bradlc.vscode-tailwindcss "Tailwind CSS" 0.16.0

# Task 4A's policy is a .cedar file. The Cedar project's extension gives it the Cedar icon in
# the Explorer and Cedar syntax colours; without it the file opens as Plain Text. Open VSX, the
# Code Editor's registry, does not carry it, so it comes from the project's GitHub release
# (Apache-2.0), pinned by version and sha256. It is cosmetic: a failed download, hash or
# install logs why, leaves the file as Plain Text, and never stops setup. Pellier ships no
# Cedar schema for the extension to validate against, and every .cedar file in the repository
# parses with the Cedar parser. 0.10.6 rather than 0.12.0: the same icon and colours, without
# 0.12.0's Testing view and Cedar CLI additions, which no lab uses.
CEDAR_EXTENSION_VERSION="0.10.6"
CEDAR_EXTENSION_SHA256="b985dd29fc19d91db368031005effa3a875e02bb0a7ec6e4a3c42eb9eb387761"
CEDAR_EXTENSION_RELEASES="https://github.com/cedar-policy/vscode-cedar/releases/download"

install_cedar_extension() {
    local name="vscode-cedar-${CEDAR_EXTENSION_VERSION}.vsix"
    local url="$CEDAR_EXTENSION_RELEASES/v${CEDAR_EXTENSION_VERSION}/$name"
    local plain=".cedar files open as Plain Text"
    local vsix_dir vsix
    vsix_dir="$(mktemp -d "${TMPDIR:-/tmp}/cedar-vsix.XXXXXX")" || return 1
    vsix="$vsix_dir/$name"
    if ! curl -fsSL --retry 3 --max-time 30 "$url" -o "$vsix"; then
        warn "  ⚠️  Cedar extension download failed; $plain"
    elif [ "$(sha256sum "$vsix" | cut -d' ' -f1)" != "$CEDAR_EXTENSION_SHA256" ]; then
        warn "  ⚠️  Cedar extension sha256 mismatch, not installed; $plain"
    else
        chmod 0755 "$vsix_dir" && chmod 0644 "$vsix"
        sudo -u "$CODE_EDITOR_USER" "$CODE_EDITOR_CMD" \
            --install-extension "$vsix" --force 2>&1 || true
        if sudo -u "$CODE_EDITOR_USER" "$CODE_EDITOR_CMD" \
            --list-extensions --show-versions 2>/dev/null |
            grep -Fxiq -- "cedar-policy.vscode-cedar@${CEDAR_EXTENSION_VERSION}"; then
            log "  ✅ Cedar ${CEDAR_EXTENSION_VERSION}"
        else
            warn "  ⚠️  Cedar extension not installed; $plain"
        fi
    fi
    rm -f "$vsix"
    rmdir "$vsix_dir"
}
install_cedar_extension || warn "  ⚠️  Cedar extension step failed; .cedar files open as Plain Text"

log "✅ VS Code extensions installed"

# ============================================================================
# STEP 9: VS CODE SETTINGS (~5 sec)
# ============================================================================

log "Configuring VS Code settings..."
SETTINGS_DIR="/home/$CODE_EDITOR_USER/.code-editor-server/data/User"
sudo -u "$CODE_EDITOR_USER" mkdir -p "$SETTINGS_DIR"

# files.exclude: the Explorer shows the whole source. Participants like to go deep
# with the code, so tests, docs, data, CI, the story arc, the starters and every
# other file stay in the tree, in Quick Open and in editor search, which inherit
# this list. Only three kinds of path are hidden: build and cache output (.git,
# .vscode, .venv, __pycache__, .pytest_cache, .ruff_cache, .DS_Store, node_modules,
# dist), runtime and generated state (logs, tmp, package.zip, .workshop-ref.json,
# .agentcore-project, .local, .worktrees), and the files that hold the box's
# configuration and credentials at any depth (.env, .env.*, .provision.env), since
# pellier/backend/.env is a fallback. Pellier.code-workspace carries the same list.
# Room-tested Code Editor appearance, identical across the two Pellier formats
# and Mosaic: 16/18 reads at arm's length on a laptop, zoomLevel 1 lifts the
# whole chrome without breaking the layout, and the forced white terminal
# foreground is the same value Mosaic already ships on this AMI, so it is known
# to render here. It is scoped to Default Dark Modern: on a light theme the
# terminal's minimum contrast ratio would turn forced white into a pale grey
# (#6C6C6C on #F8F8F8), where the theme's own text is #3B3B3B.
# The lab files link into pellier/backend, which Pyright does not search on its
# own: every lab Python file then opened with "Import ... could not be resolved"
# warnings, a yellow file name and a Problems count, as if the participant's
# edit were wrong. extraPaths points it at the backend, so a warning is real.
# task.reconnection lets a reload reattach the workshop terminal (its task's
# problem matcher, in configure_participant_workspace.py, makes it reconnectable)
# instead of opening another. Explorer and editor-tab badges are off: the lab
# files are links, and a link arrow beside each one, in the Explorer or on its
# tab, reads as something wrong; a file with a real problem still shows in colour.
# Terminal tabs are off, so a drop-down in the panel title picks the terminal. The
# tab list is narrow, and hovering the workshop terminal's tab covers its name with
# Split, Rerun Task and Kill: returning to a running deploy by clicking that name
# reran the task, which started a fresh terminal and stopped the deploy.
# extensions.allowed names the one release of each extension the editor may offer. Without it
# Code Editor attaches the registry's newest release to every installed extension, and the
# Extensions badge reads "1 requires update" once one is published after the pins. Each
# version here must equal its install pin above; test_bootstrap_editor_extensions.py holds them.
# Keep this block strict JSON - the readiness contract parses it with
# json.loads, not a JSONC reader.
cat > "$SETTINGS_DIR/settings.json" << 'VSCODE_SETTINGS'
{
    "workbench.colorTheme": "Default Dark Modern",
    "workbench.colorCustomizations": {
        "[Default Dark Modern]": {
            "terminal.foreground": "#FFFFFF"
        }
    },
    "editor.fontSize": 16,
    "editor.stickyScroll.enabled": false,
    "terminal.integrated.fontSize": 18,
    "window.zoomLevel": 1,
    "explorer.compactFolders": false,
    "explorer.autoReveal": true,
    "python.analysis.extraPaths": ["/workshop/sample-pellier-agentic-search-apg/pellier/backend"],
    "task.reconnection": true,
    "terminal.integrated.tabs.enabled": false,
    "explorer.decorations.badges": false,
    "workbench.editor.decorations.badges": false,
    "git.enabled": false,
    "git.decorations.enabled": false,
    "git.showProgress": false,
    "git.autofetch": false,
    "scm.diffDecorations": "none",
    "aws.telemetry": false,
    "remote.autoForwardPorts": false,
    "aws.suppressPrompts": {
        "minIdeVersion": true,
        "ssoCacheError": true,
        "createCredentialsProfile": true,
        "remoteConnected": true,
        "codeCatalystConnectionExpired": true,
        "yamlExtPrompt": true,
        "regionAddAutomatically": true
    },
    "amazonQ.telemetry": false,
    "amazonQ.shareContentWithAWS": false,
    "amazonQ.disableNotifications": true,
    "amazonQ.suppressPrompts": {
        "codeWhispererNewWelcomeMessage": true,
        "amazonQWelcomePage": true,
        "codeWhispererConnectionExpired": true,
        "createCredentialsProfile": true,
        "amazonQSessionConfigurationMessage": true,
        "minIdeVersion": true,
        "ssoCacheError": true
    },
    "extensions.autoUpdate": false,
    "extensions.autoCheckUpdates": false,
    "extensions.allowed": {
        "ms-python.debugpy": ["2026.6.0"],
        "ms-python.python": ["2026.4.0"],
        "ms-pyright.pyright": ["1.1.402"],
        "dbaeumer.vscode-eslint": ["3.0.34"],
        "esbenp.prettier-vscode": ["12.4.0"],
        "bradlc.vscode-tailwindcss": ["0.16.0"],
        "cedar-policy.vscode-cedar": ["0.10.6"]
    },
    "extensions.ignoreRecommendations": true,
    "redhat.telemetry.enabled": false,
    "telemetry.telemetryLevel": "off",
    "security.workspace.trust.startupPrompt": "never",
    "security.workspace.trust.enabled": false,
    "security.workspace.trust.banner": "never",
    "security.workspace.trust.emptyWindow": false,
    "workbench.startupEditor": "none",
    "workbench.welcomePage.walkthroughs.openOnInstall": false,
    "workbench.tips.enabled": false,
    "update.showReleaseNotes": false,
    "terminal.integrated.defaultProfile.linux": "bash",
    "task.allowAutomaticTasks": "on",
    "python.defaultInterpreterPath": "/usr/bin/python3.14",
    "python.analysis.typeCheckingMode": "off",
    "python.testing.pytestEnabled": true,
    "files.autoSave": "afterDelay",
    "files.autoSaveDelay": 1000,
    "files.exclude": {
        "**/.git": true,
        "**/.vscode": true,
        "**/.venv": true,
        "**/__pycache__": true,
        "**/.pytest_cache": true,
        "**/.ruff_cache": true,
        "**/.DS_Store": true,
        "**/node_modules": true,
        "**/dist": true,
        "logs": true,
        "tmp": true,
        "package.zip": true,
        ".workshop-ref.json": true,
        ".agentcore-project": true,
        ".local": true,
        ".worktrees": true,
        "**/.env": true,
        "**/.env.*": true,
        "**/.provision.env": true
    }
}
VSCODE_SETTINGS

chown -R "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$SETTINGS_DIR"

log "✅ VS Code user settings configured"

# The terminal drop-down's last entry, "Show Tabs", deletes the tabs setting above and turns
# the tab list, with its Rerun Task hover, back on for the rest of the event. A path unit
# watches the settings file and keep_terminal_tabs_off.py puts the setting back, so a
# mis-pick flips straight back to the drop-down. The script leaves a file already off alone,
# so its own write ends the loop.
cat > /etc/systemd/system/pellier-terminal-tabs.service << EOF
[Unit]
Description=Turn Code Editor terminal tabs back off for the workshop
StartLimitIntervalSec=0

[Service]
Type=oneshot
User=$CODE_EDITOR_USER
ExecStart=/usr/bin/python3 $HOME_FOLDER/$REPO_NAME/scripts/keep_terminal_tabs_off.py $SETTINGS_DIR/settings.json
EOF
cat > /etc/systemd/system/pellier-terminal-tabs.path << EOF
[Unit]
Description=Watch Code Editor's user settings for terminal tabs

[Path]
PathChanged=$SETTINGS_DIR/settings.json

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now pellier-terminal-tabs.path
log "✅ Terminal tabs stay off"

# ============================================================================
# STEP 10: PYTHON SETUP (~10 sec)
# ============================================================================

log "Installing locked workshop dependencies..."

# Install backend dependencies from requirements.lock — boto3, FastAPI,
# Strands SDK, psycopg, etc. The workshop app needs all of these
# at runtime; the pip install must succeed for the pellier service to
# start.
REQUIREMENTS="$HOME_FOLDER/$REPO_NAME/pellier/backend/requirements.lock"
if [ -f "$REQUIREMENTS" ]; then
    log "Installing backend dependencies from requirements.lock..."
    sudo -u "$CODE_EDITOR_USER" python3.14 -m pip install --user --require-hashes -r "$REQUIREMENTS" 2>&1 \
        | tee /var/log/pellier-pip-install.log
    PIP_EXIT=${PIPESTATUS[0]}
    if [ "$PIP_EXIT" -ne 0 ]; then
        error "Locked dependency install failed (exit $PIP_EXIT); see /var/log/pellier-pip-install.log"
    else
        log "✅ Backend dependencies installed"
        log "✅ Locked backend dependency set is available to Python"
    fi
else
    error "requirements.lock missing at $REQUIREMENTS"
fi

# Set AWS region and workshop shortcuts for user environment
log "Configuring AWS region and workshop shortcuts..."
# Write the resolved region literally (the prior single-quoted heredoc wrote
# the string "$AWS_REGION" verbatim → a self-referential, empty export). The
# aliases below stay literal, so emit the AWS block separately (unquoted) then
# the shortcuts block (quoted).
cat >> "/home/$CODE_EDITOR_USER/.bashrc" << EOF

# AWS Configuration
export AWS_REGION="$AWS_REGION"
export AWS_DEFAULT_REGION="$AWS_REGION"
EOF
cat >> "/home/$CODE_EDITOR_USER/.bashrc" << 'EOF'

# Workshop shortcuts
alias workshop='cd /workshop'
alias pellier='cd /workshop/sample-pellier-agentic-search-apg/pellier'

# Load .env file if it exists. The repo .env is written by the labs stage
# (bootstrap-labs.sh) at REPO_PATH/.env, NOT /workshop/.env — match that path
# so this stage-1 block isn't a dead no-op. bootstrap-labs.sh appends its own
# (richer, PG*-exporting) source block after this one; this is the defensive
# floor if that stage doesn't run.
if [ -f /workshop/sample-pellier-agentic-search-apg/.env ]; then
    set -a
    source /workshop/sample-pellier-agentic-search-apg/.env
    set +a
fi

# Add local bin to PATH
export PATH="/opt/pellier/bin:$HOME/.local/bin:$PATH"

# Every Code Editor terminal starts at the repository root, where the guide's commands run;
# the workshop terminal (the folderOpen task sets PELLIER_WORKSHOP_TERMINAL) also prints the
# welcome. A reload reattaches that terminal rather than opening another.
if [[ $- == *i* && "${TERM_PROGRAM:-}" == "vscode" ]]; then
    cd /workshop/sample-pellier-agentic-search-apg || true
    if [[ -n "${PELLIER_WORKSHOP_TERMINAL:-}" ]]; then
        bash scripts/workshop-banner.sh
    fi
fi
EOF

chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "/home/$CODE_EDITOR_USER/.bashrc"

log "✅ Python ${PY_VER} configured"

# ============================================================================
# STEP 11: FINAL VERIFICATION (~5 sec)
# ============================================================================

log "Performing final verification..."

# Verify Code Editor service
if systemctl is-active --quiet "code-editor@$CODE_EDITOR_USER"; then
    log "✅ Code Editor service is active"
else
    error "Code Editor service is not running"
fi

# Verify Code Editor responding
HTTP_CODE=$(probe_editor_http "http://127.0.0.1:8080${CODE_EDITOR_BASE_PATH%/}/")
if [ "$HTTP_CODE" = "302" ] || [ "$HTTP_CODE" = "200" ]; then
    log "✅ Code Editor verified running (HTTP $HTTP_CODE)"
else
    error "Code Editor authenticated HTTP check returned $HTTP_CODE"
fi

# Verify Nginx
if systemctl is-active --quiet nginx; then
    log "✅ Nginx verified running"
else
    error "Nginx is not running"
fi

# Verify Nginx proxy
NGINX_CODE=$(probe_editor_http "http://127.0.0.1${CODE_EDITOR_BASE_PATH%/}/" \
    -H "X-Pellier-Origin-Verify: $ORIGIN_VERIFY_TOKEN")
if [ "$NGINX_CODE" = "302" ] || [ "$NGINX_CODE" = "200" ]; then
    log "✅ Nginx proxy verified (HTTP $NGINX_CODE)"
else
    error "Nginx authenticated proxy HTTP check returned $NGINX_CODE"
fi

# ============================================================================
# STEP 12: RUN STAGE 2 AND PROVE READINESS
# ============================================================================
#
# CloudFormation must not report the box ready while the workshop application is
# still building in a detached process. Stage 2 owns the deployed application,
# authenticated Operator sign-in, managed Runtime smoke, and durable receipt
# checks, so it is the readiness boundary.
#
# The manifest is deliberately root-owned and mode 0600. It carries the
# CloudFormation inputs Stage 2 needs without embedding an ever-growing,
# shell-quoted sudo command in this script.
STAGE2_ENV_MANIFEST="/etc/pellier/bootstrap-stage2.env"

write_stage2_manifest() {
    local manifest_dir temp_manifest name value
    manifest_dir="$(dirname "$STAGE2_ENV_MANIFEST")"
    mkdir -p "$manifest_dir"
    chmod 700 "$manifest_dir"
    temp_manifest="$(mktemp "${manifest_dir}/bootstrap-stage2.XXXXXX")"

    for name in \
        CODE_EDITOR_USER HOME_FOLDER REPO_NAME REPO_URL \
        WORKSHOP_FORMAT WORKSHOP_BRANCH WORKSHOP_ID WORKSHOP_STACK_NAME \
        PELLIER_DEPLOYMENT_SUFFIX \
        WORKSHOP_SOURCE_REVISION AWS_REGION AWS_DEFAULT_REGION \
        DB_SECRET_ARN STORE_TOOLS_SECRET_ARN OPERATOR_TOOLS_SECRET_ARN DB_CLUSTER_ARN DB_CLUSTER_ENDPOINT DB_NAME \
        ASSETS_BUCKET_NAME ASSETS_BUCKET_PREFIX \
        BEDROCK_EMBEDDING_MODEL BEDROCK_RERANK_MODEL \
        BEDROCK_OPUS_MODEL \
        COGNITO_USER_POOL_ID COGNITO_POOL_ID COGNITO_POOL \
        COGNITO_CLIENT_ID COGNITO_CLIENT COGNITO_DOMAIN COGNITO_REGION \
        COGNITO_TEST_CREDENTIALS_SECRET_ARN COGNITO_CLIENT_SECRET_ARN \
        AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN \
        AGENTCORE_RUNTIME_LOG_RETENTION_DAYS TS_DESIRED_SAMPLING \
        AGENTCORE_ALLOW_SHARED_TRACE_LOG_CHANGES \
        ORIGIN_VERIFY_TOKEN OAUTH_REDIRECT_URI
    do
        value="${!name:-}"
        if [ "$name" = "AGENTCORE_ALLOW_SHARED_TRACE_LOG_CHANGES" ]; then
            value="${value:-false}"
        fi
        printf 'export %s=%q\n' "$name" "$value" >> "$temp_manifest"
    done

    chown root:root "$temp_manifest"
    chmod 600 "$temp_manifest"
    mv -f "$temp_manifest" "$STAGE2_ENV_MANIFEST"
}

signal_cloudformation() {
    local status="$1" reason="$2" data="$3"
    local attempt response http_code

    if [ -z "${CFN_WAIT_HANDLE}" ]; then
        log "ℹ️  CFN_WAIT_HANDLE not set - development mode"
        return 0
    fi

    for attempt in {1..5}; do
        response="$(curl -X PUT -H 'Content-Type:' \
            --data-binary "{\"Status\":\"${status}\",\"Reason\":\"${reason}\",\"UniqueId\":\"Pellier-$(date +%s)\",\"Data\":\"${data}\"}" \
            -w "\nHTTP_CODE:%{http_code}" \
            --max-time 10 \
            "$CFN_WAIT_HANDLE" 2>&1)"
        http_code="$(echo "$response" | grep -o "HTTP_CODE:[0-9]*" | cut -d: -f2)"
        if [ "$http_code" = "200" ]; then
            log "✅ CloudFormation ${status,,} signal accepted (HTTP 200)"
            printf '%s\n' "$response" > "/tmp/cfn-signal-${status,,}.log"
            return 0
        fi
        warn "CloudFormation ${status,,} signal attempt $attempt failed (HTTP: ${http_code:-unknown})"
        sleep 2
    done
    return 1
}

if [ -z "${STAGE2_SCRIPT_URL}" ]; then
    if [ -n "${CFN_WAIT_HANDLE}" ]; then
        signal_cloudformation "FAILURE" "Stage 2 bootstrap URL missing" "Pellier workshop did not reach readiness" || true
        error "STAGE2_SCRIPT_URL is required when Stage 1 owns the CloudFormation signal"
    fi
    # The governed CloudFormation UserData runs both checked-out scripts and
    # its own final health gate. Return control without sending any signal.
    log "Environment ready; the calling UserData must run bootstrap-labs.sh and the governed health gate"
    exit 0
fi

log "Running Stage 2: Labs Bootstrap and governed readiness gate..."
mkdir -p "$HOME_FOLDER"
chown -R "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$HOME_FOLDER"
chmod 755 "$HOME_FOLDER"
write_stage2_manifest

curl -fsSL "$STAGE2_SCRIPT_URL" -o /tmp/bootstrap-labs.sh
chmod 700 /tmp/bootstrap-labs.sh

stage2_ok=true
if bash -c 'source "$1"; exec /tmp/bootstrap-labs.sh' -- "$STAGE2_ENV_MANIFEST" \
    2>&1 | tee /var/log/bootstrap-labs.log; then
    log "✅ Stage 2 and governed readiness gate completed"
else
    stage2_ok=false
fi

# Stage 2's exit status says the script ended. Its provisioning state file says
# how far it proved: PROVISIONING -> APP_READY -> MANAGED_READY -> E2E_PROVED,
# or FAILED. A governed box is ready only at E2E_PROVED; the builders format is
# ready once the application answered /api/health. Anything else, including an
# absent file from a Stage 2 that never started, is reported to CloudFormation
# as a failure with the state in the reason.
PROVISION_STATE_FILE="${PELLIER_PROVISION_STATE_FILE:-/var/lib/pellier/provision-state}"
provision_state="$(cat "$PROVISION_STATE_FILE" 2>/dev/null | tr -d '[:space:]' || true)"
log "Provision state after Stage 2: ${provision_state:-absent}"

if [ "$stage2_ok" != true ]; then
    signal_cloudformation "FAILURE" \
        "Stage 2 or governed readiness failed (provision state ${provision_state:-absent})" \
        "See /var/log/bootstrap-labs.log" || true
    error "Stage 2 did not prove an application-ready governed workshop"
fi

case "${WORKSHOP_FORMAT:-governed}:${provision_state}" in
    governed:E2E_PROVED)
        log "✅ Governed provisioning reached E2E_PROVED"
        ;;
    builders:APP_READY|builders:MANAGED_READY|builders:E2E_PROVED)
        log "✅ Builders provisioning reached ${provision_state}"
        ;;
    *)
        signal_cloudformation "FAILURE" \
            "Provision state is ${provision_state:-absent}, not proved for the ${WORKSHOP_FORMAT:-governed} format" \
            "See /var/log/bootstrap-labs.log" || true
        error "Stage 2 ended in provision state ${provision_state:-absent}; refusing to report the workshop ready"
        ;;
esac

# ============================================================================
# STEP 13: SIGNAL CLOUDFORMATION SUCCESS
# ============================================================================

if ! signal_cloudformation \
    "SUCCESS" \
    "Stage 2 plus governed readiness succeeded" \
    "Authenticated sign-in, managed invocation, and durable evidence receipt passed"; then
    error "CRITICAL: Failed to signal CloudFormation readiness after 5 attempts"
fi

# ============================================================================
# SUMMARY
# ============================================================================

log "=========================================="
log "Stage 1: Environment Bootstrap Complete!"
log "=========================================="
echo ""
echo "✅ Code Editor ready and accessible"
echo "✅ VS Code extensions installed"
echo "✅ Python ${PY_VER} configured"
echo "✅ Stage 2 application and governed readiness checks passed"
echo "✅ CloudFormation signaled after the workshop proved ready"
echo ""
echo "Use the CloudFormation Code Editor URL and password output to connect."
echo ""
log "=========================================="

exit 0
