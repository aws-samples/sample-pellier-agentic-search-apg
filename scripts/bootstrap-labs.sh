#!/bin/bash
# Pellier Workshop - Stage 2: Labs Bootstrap
# Optimizations: Parallel pip installs, reduced redundancy, faster execution
# Duration: ~12-15 minutes

set -euo pipefail

# Workshop Python aliases are separate from AL2023 system Python.
export PATH="/opt/pellier/bin:$PATH"

# ============================================================================
# PARAMETERS & LOGGING
# ============================================================================
CODE_EDITOR_USER="${CODE_EDITOR_USER:-participant}"
HOME_FOLDER="${HOME_FOLDER:-/workshop}"
REPO_NAME="sample-pellier-agentic-search-apg"
REPO_PATH="$HOME_FOLDER/$REPO_NAME"
AWS_REGION="${AWS_REGION:-us-east-1}"
# This branch is the governed flagship. Every in-script branch below reads this one
# value, so an operator who runs bootstrap without exporting it gets the governed
# path rather than silently taking the builders path on a governed checkout.
WORKSHOP_FORMAT="${WORKSHOP_FORMAT:-governed}"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
log() { echo -e "${GREEN}[$(date +'%H:%M:%S')]${NC} $1"; }
warn() { echo -e "${YELLOW}[$(date +'%H:%M:%S')] WARNING:${NC} $1"; }
fail() { echo -e "${RED}[$(date +'%H:%M:%S')] ERROR:${NC} $1"; set_provision_state FAILED; exit 1; }

# ----------------------------------------------------------------------------
# Provisioning state machine.
#
# One word in one file answers "how far did bootstrap actually get" for
# CloudFormation, for the health gate, and for an operator on the box:
#
#   PROVISIONING   bootstrap has started
#   APP_READY      the pellier service answered /api/health
#   MANAGED_READY  the managed Runtime, Gateway, Memory and Policy proof passed
#   E2E_PROVED     the post-boot health gate passed in the governed format
#   FAILED         any fatal path (every one of them goes through fail() above)
#
# bootstrap-environment.sh signals CloudFormation SUCCESS only from E2E_PROVED
# (governed) or APP_READY and later (builders). health-gate.sh requires
# E2E_PROVED in the governed format outside bootstrap's own proving runs.
# The directory is shared with the reset's quarantine marker and is
# group-writable by the participant so reset can write and clear that marker
# without a sudoers entry naming the file.
# ----------------------------------------------------------------------------
PELLIER_STATE_DIR="/var/lib/pellier"
PROVISION_STATE_FILE="${PELLIER_PROVISION_STATE_FILE:-/var/lib/pellier/provision-state}"
set_provision_state() {
    local state="$1"
    mkdir -p "$(dirname "$PROVISION_STATE_FILE")" 2>/dev/null || true
    if printf '%s\n' "$state" > "$PROVISION_STATE_FILE" 2>/dev/null; then
        chmod 0644 "$PROVISION_STATE_FILE" 2>/dev/null || true
        log "Provision state: ${state}"
    else
        warn "Could not record provision state ${state} at $PROVISION_STATE_FILE"
    fi
}
mkdir -p "$PELLIER_STATE_DIR"
chown "root:$CODE_EDITOR_USER" "$PELLIER_STATE_DIR" 2>/dev/null \
    || warn "Could not group-own $PELLIER_STATE_DIR for $CODE_EDITOR_USER; reset cannot write its quarantine marker"
chmod 0775 "$PELLIER_STATE_DIR"
set_provision_state PROVISIONING

write_status_json() {
    local status="$1"
    local managed_status="$2"
    local managed_path="$3"
    cat > /tmp/workshop-ready.json << EOF
{
    "status": "${status}",
    "timestamp": "$(date -Iseconds)",
    "stage": "labs-bootstrap",
    "components": {
        "pellier_backend": "ready",
        "pellier_frontend": "ready",
        "database_config": "ready"
    },
    "builders_managed_path": {
        "status": "${managed_status}",
        "details_path": "${managed_path}"
    }
}
EOF
    chmod 644 /tmp/workshop-ready.json
}
upsert_env() {
    local key="$1"
    local value="$2"
    local env_file="$3"
    if grep -q "^${key}=" "$env_file" 2>/dev/null; then
        sed -i "s|^${key}=.*|${key}=${value}|" "$env_file"
    else
        echo "${key}=${value}" >> "$env_file"
    fi
}

# .pgpass is colon-delimited; libpq requires a backslash before any literal
# ':' or '\' inside a field. Escape backslashes FIRST so the escape character
# introduced by the second substitution is never itself re-escaped.
pgpass_escape() {
  local value=$1
  value=${value//\\/\\\\}
  value=${value//:/\\:}
  printf '%s' "$value"
}

log "=========================================="
log "Pellier Stage 2: Labs Bootstrap (Optimized)"
log "=========================================="

# ============================================================================
# STEP 1: CLONE REPOSITORY (~30 sec)
# ============================================================================
# On a Workshop Studio box the CloudFormation UserData has already cloned the
# repo at an immutable pinned SHA (RepoRevision) into exactly this path, and it
# exports WORKSHOP_SOURCE_REVISION as the provenance record. So the branch below
# is NOT the event path -- it is the local-dev / manual-rerun fallback, which
# gets whatever origin/HEAD points at. Everything after the clone assumes the
# tree is present, so a failure here must stop rather than warn-and-continue.
REPO_URL="${REPO_URL:-https://github.com/aws-samples/sample-pellier-agentic-search-apg.git}"

# The branch IS the workshop: `governed` carries the flagship two-hour lab set,
# `main` the one-hour builders session. Deriving the branch from WORKSHOP_FORMAT
# is what stops the two from ever disagreeing -- the clone used to pass no
# --branch at all, so it took whatever origin/HEAD resolved to. That is `main`,
# which has no workshop/, no WORKSHOP.md and no VOICE.md, so a governed run on
# this path installed the wrong workshop, warn-and-skipped ~30 migrations, and
# still printed a success line.
case "${WORKSHOP_FORMAT}" in
    governed) WORKSHOP_BRANCH="${WORKSHOP_BRANCH:-governed}" ;;
    *)        WORKSHOP_BRANCH="${WORKSHOP_BRANCH:-main}" ;;
esac

log "Cloning repository..."
if [ ! -d "$REPO_PATH" ]; then
    # --depth 1: .git is deleted moments later, so full history is pure
    # download cost. 2>&1 into a variable, not 2>/dev/null: the old code
    # discarded the one line that says why the clone failed.
    clone_log=$(sudo -u "$CODE_EDITOR_USER" git clone --depth 1 \
        --branch "$WORKSHOP_BRANCH" \
        "$REPO_URL" "$REPO_PATH" 2>&1) \
        || fail "Clone of ${REPO_URL} (branch ${WORKSHOP_BRANCH}) failed: ${clone_log}"

    # Record what was delivered BEFORE .git is removed. This is the only
    # post-provision answer to "which content is this box running?". It records
    # the branch actually requested, not a placeholder: a provenance file that
    # says `<default-branch>` is recording that it does not know.
    resolved_sha=$(sudo -u "$CODE_EDITOR_USER" git -C "$REPO_PATH" rev-parse HEAD 2>/dev/null || echo unknown)
    sudo -u "$CODE_EDITOR_USER" tee "$REPO_PATH/.workshop-ref.json" >/dev/null << EOF
{
    "repo_url": "${REPO_URL}",
    "repo_ref": "${WORKSHOP_BRANCH}",
    "resolved_sha": "${resolved_sha}",
    "cloned_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
    "clone_path": "bootstrap-fallback"
}
EOF

    log "✅ Repository cloned (${WORKSHOP_BRANCH} @ ${resolved_sha:0:8})"
else
    log "✅ Repository exists"
fi

# Assert the tree carries the workshop this run is configured for, on BOTH the
# event path and the fallback. The event path is pinned by CloudFormation, but
# a pinned SHA on the wrong branch is exactly as wrong as an unpinned clone, and
# every step below assumes the content is present. Checking one governed-only
# path is cheaper than discovering it thirty warn-and-skipped migrations later.
if [ "${WORKSHOP_FORMAT}" = "governed" ] && [ ! -d "$REPO_PATH/workshop/starters" ]; then
    fail "WORKSHOP_FORMAT=governed but ${REPO_PATH} has no workshop/starters. \
This tree is not the governed workshop (branch requested: ${WORKSHOP_BRANCH}). \
Re-run with WORKSHOP_BRANCH=governed, or set WORKSHOP_FORMAT to match the tree."
fi

# Remove .git on BOTH paths, not just the fallback.
#
# The fallback above always deleted it. The event path did not, so a Workshop
# Studio box shipped with a live detached checkout at the pinned SHA and the
# workspace stayed on live git. `"git.enabled": false` hides the Source Control
# panel, but the terminal is untouched: `git checkout -- .` silently reverts the
# task file a participant is midway through, and `git stash` loses it
# with no visible trace. Neither is a thing anyone does on purpose; both are
# things people type out of habit.
#
# Safe to remove here because nothing downstream reads it:
#   - the pinned-SHA assertion runs in CloudFormation UserData, before this
#     script (`git rev-parse HEAD` = RepoRevision),
#   - provenance on the event path is WORKSHOP_SOURCE_REVISION, exported by the
#     same UserData, and on the fallback path .workshop-ref.json written above,
#   - no application code shells out to git,
#   - no lab instructs a participant to run git.
if [ -d "$REPO_PATH/.git" ]; then
    # Record provenance for the event path too, so "which content is this box
    # running?" has a file answer after .git is gone, not just an env var that
    # dies with the shell.
    if [ ! -f "$REPO_PATH/.workshop-ref.json" ]; then
        event_sha=$(sudo -u "$CODE_EDITOR_USER" git -C "$REPO_PATH" rev-parse HEAD 2>/dev/null || echo unknown)
        sudo -u "$CODE_EDITOR_USER" tee "$REPO_PATH/.workshop-ref.json" >/dev/null << EOF
{
    "repo_url": "${REPO_URL}",
    "repo_ref": "${WORKSHOP_SOURCE_REVISION:-<pinned>}",
    "resolved_sha": "${event_sha}",
    "cloned_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
    "clone_path": "cloudformation-userdata"
}
EOF
    fi
    # A deleted lab file or lab folder cannot come back from the workspace, so the pinned
    # history moves outside it, root-owned and read-only, instead of being deleted. A lab
    # reset reads the shipped files from it with `git --git-dir=... show HEAD:<path>`. The
    # workspace still has no .git, and GIT_DIR is never set for the participant. This stops
    # the habitual `git checkout -- .`; it is not a defence against deliberate Git plumbing.
    LAB_SOURCE_GIT="/opt/pellier/source.git"
    install -d -m 0755 /opt/pellier
    rm -rf "$LAB_SOURCE_GIT"
    mv "$REPO_PATH/.git" "$LAB_SOURCE_GIT" \
        || fail "Could not move the pinned history to ${LAB_SOURCE_GIT}"
    chown -hR root:root "$LAB_SOURCE_GIT"
    chmod -R a+rX,go-w "$LAB_SOURCE_GIT"
    # A history the participant cannot read would only show at the event, as a failed reset.
    # Run from / so Git never needs the working directory (root's may be unreadable to the
    # participant), and keep stderr out of the revision so a warning cannot fail the compare.
    probe_err=$(mktemp)
    pinned_head=$(cd / && sudo -u "$CODE_EDITOR_USER" git -c "safe.directory=$LAB_SOURCE_GIT" \
        --git-dir="$LAB_SOURCE_GIT" rev-parse HEAD 2>"$probe_err") \
        || fail "${CODE_EDITOR_USER} cannot read the pinned history at ${LAB_SOURCE_GIT}: $(cat "$probe_err")"
    rm -f "$probe_err"
    recorded_sha=$(jq -r '.resolved_sha // empty' "$REPO_PATH/.workshop-ref.json" 2>/dev/null || true)
    if [ -n "$recorded_sha" ] && [ "$recorded_sha" != "unknown" ] \
        && [ "$pinned_head" != "$recorded_sha" ]; then
        fail "The pinned history at ${LAB_SOURCE_GIT} is at ${pinned_head}, expected ${recorded_sha}"
    fi
    log "✅ Workspace detached from git (history kept read-only at ${LAB_SOURCE_GIT})"
fi

# ============================================================================
# STEP 2: FETCH DB CREDENTIALS (~10 sec)
# ============================================================================
log "Fetching database credentials..."
export DB_HOST="" DB_PORT="5432" DB_USER="" DB_PASSWORD="" DB_NAME="${DB_NAME:-pellier}"

if [ -n "${DB_SECRET_ARN:-}" ]; then
    DB_SECRET=$(aws secretsmanager get-secret-value --secret-id "$DB_SECRET_ARN" --region "$AWS_REGION" --query SecretString --output text 2>/dev/null || echo "")
    if [ -n "$DB_SECRET" ]; then
        DB_HOST=$(echo "$DB_SECRET" | jq -r '.host // empty')
        DB_USER=$(echo "$DB_SECRET" | jq -r '.username // empty')
        DB_PASSWORD=$(echo "$DB_SECRET" | jq -r '.password // empty')
        DB_NAME=$(echo "$DB_SECRET" | jq -r --arg default_db "${DB_NAME:-pellier}" '.dbname // .database // $default_db')
        log "✅ Database credentials retrieved"
    fi
fi

# ============================================================================
# STEP 3: CREATE .ENV FILES (~5 sec) - CONSOLIDATED
# ============================================================================
log "Creating environment files..."

# Frontend .env (always create).
#
# Single-process model: FastAPI on :8000 serves BOTH the built SPA
# and /api, so the browser hits the same origin for both — no
# separate API origin is needed. API paths and assets both use the application
# prefix, leaving the managed browser workspace's own /api namespace intact.
# VITE_COGNITO_* come from the CloudFormation-provisioned pool and client.
[ -d "$REPO_PATH/pellier/frontend" ] && cat > "$REPO_PATH/pellier/frontend/.env" << EOF
VITE_API_URL=
VITE_BASE_PATH=/ports/8000/
VITE_AWS_REGION=$AWS_REGION
VITE_ENABLE_LAB2=true
VITE_COGNITO_DOMAIN=${VITE_COGNITO_DOMAIN:-}
VITE_COGNITO_CLIENT_ID=${VITE_COGNITO_CLIENT_ID:-}
EOF

# Backend/Root .env (if DB available)
if [ -n "$DB_HOST" ]; then
    DB_CLUSTER_ARN="${DB_CLUSTER_ARN:-}"
    if [ -z "$DB_CLUSTER_ARN" ]; then
        DB_CLUSTER_ARN="arn:aws:rds:${AWS_REGION}:$(aws sts get-caller-identity --query Account --output text):cluster:pellier-cluster"
    fi

    # URL-encode the password for DATABASE_URL. Aurora master secrets
    # routinely contain @ : / ? % which must be percent-encoded inside
    # a postgresql:// URL or psycopg will misparse the string.
    DB_PASSWORD_URLENC=$(python3.14 -c "import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=''))" "$DB_PASSWORD")

    # Cognito's hosted-UI client is confidential. The browser never receives
    # this value, but the server-side authorization-code exchange, refresh, and
    # revoke calls must authenticate with it. CloudFormation exports the
    # Secrets Manager ARN rather than the value itself, so resolve it only on
    # the workshop host and write it only to the private root/backend .env.
    # Never echo the secret or its payload.
    COGNITO_CLIENT_SECRET=""
    if [ -n "${COGNITO_CLIENT_SECRET_ARN:-}" ]; then
        _cognito_secret_payload="$(aws secretsmanager get-secret-value \
            --secret-id "$COGNITO_CLIENT_SECRET_ARN" \
            --region "$AWS_REGION" \
            --query SecretString \
            --output text 2>/dev/null || true)"
        if [ -n "$_cognito_secret_payload" ]; then
            COGNITO_CLIENT_SECRET="$(printf '%s' "$_cognito_secret_payload" | python3.14 -c '
import json
import sys

raw = sys.stdin.read().strip()
try:
    value = json.loads(raw)
except json.JSONDecodeError:
    value = raw
print(value.get("client_secret", "") if isinstance(value, dict) else value)
' 2>/dev/null || true)"
        fi
        if [ -n "$COGNITO_CLIENT_SECRET" ]; then
            log "✅ Cognito Hosted UI client secret resolved for server-side token exchange"
        else
            warn "⚠️  Cognito Hosted UI client secret could not be resolved; sign-in callback will fail closed"
        fi
    fi

    # Write the .env with single-quoted values so a downstream
    # `set -a; source .env; set +a` reads them as literals. Without
    # the quotes, any $ in DB_PASSWORD would expand at source time
    # — a real failure mode where a generated password containing
    # `$Z…` triggered "unbound variable" errors under `set -u`.
    #
    # DB_PASSWORD and PGPASSWORD use bash's ${VAR@Q} quoting transform rather
    # than a hand-written '${DB_PASSWORD}' literal, so this line does not
    # depend on the master secret ever excluding a literal single quote. The
    # secret is in fact generated with ExcludeCharacters '"@/\'' (i.e. " @ /
    # \ ') — see MasterSecret.GenerateSecretString in assets/pellier-database.yml
    # in both Workshop Studio repos that consume this source. @Q removes the
    # dependency for every consumer that is a shell, which is most of them
    # (`source .env`). It does NOT remove it for systemd: the pellier.service
    # unit below reads this same file via EnvironmentFile=, and systemd parses
    # it with its own simple syntax, not a shell. For a value containing a
    # literal single quote, @Q emits the shell idiom 'a'\'''b', which systemd
    # does not understand, so that path is still safe only because the secret
    # excludes the quote. Measured on bash 5.3: @Q emits plain single-quoted
    # output for $, backtick, ;, backslash and space, so those are covered.
    # Widening ExcludeCharacters to permit a quote would leave every shell site
    # correct and silently break the unit.
    #
    # The secret also does NOT exclude ':', which is why the .pgpass write
    # below goes through pgpass_escape instead of trusting the character set.
    cat > "$REPO_PATH/.env" << EOF
DB_SECRET_ARN='${DB_SECRET_ARN:-}'
STORE_TOOLS_SECRET_ARN='${STORE_TOOLS_SECRET_ARN:-}'
OPERATOR_TOOLS_SECRET_ARN='${OPERATOR_TOOLS_SECRET_ARN:-}'
DB_CLUSTER_ARN='${DB_CLUSTER_ARN}'
AURORA_ANALYTICS_ROLE_ARN='${AURORA_ANALYTICS_ROLE_ARN:-}'
DB_HOST='${DB_HOST}'
DB_PORT='${DB_PORT}'
DB_NAME='${DB_NAME}'
DB_USER='${DB_USER}'
DB_PASSWORD=${DB_PASSWORD@Q}
DATABASE_URL='postgresql://${DB_USER}:${DB_PASSWORD_URLENC}@${DB_HOST}:${DB_PORT}/${DB_NAME}'
PGHOST='${DB_HOST}'
PGPORT='${DB_PORT}'
PGUSER='${DB_USER}'
PGPASSWORD=${DB_PASSWORD@Q}
PGDATABASE='${DB_NAME}'
AWS_REGION='${AWS_REGION}'
AWS_DEFAULT_REGION='${AWS_REGION}'
BEDROCK_EMBEDDING_MODEL='${BEDROCK_EMBEDDING_MODEL:-us.cohere.embed-v4:0}'
BEDROCK_RERANK_MODEL='${BEDROCK_RERANK_MODEL:-cohere.rerank-v3-5:0}'
BEDROCK_OPUS_MODEL='${BEDROCK_OPUS_MODEL:-global.anthropic.claude-opus-5-5}'
WORKSHOP_ID='${WORKSHOP_ID:-dat416}'
WORKSHOP_FORMAT='${WORKSHOP_FORMAT:-governed}'
PELLIER_DEPLOYMENT_SUFFIX='${PELLIER_DEPLOYMENT_SUFFIX:-}'
AUTH_MODE='${AUTH_MODE:-cognito}'
COGNITO_USER_POOL_ID='${COGNITO_USER_POOL_ID:-}'
COGNITO_POOL_ID='${COGNITO_USER_POOL_ID:-}'
COGNITO_CLIENT_ID='${COGNITO_CLIENT_ID:-}'
COGNITO_CLIENT_SECRET=${COGNITO_CLIENT_SECRET@Q}
COGNITO_CLIENT_SECRET_ARN='${COGNITO_CLIENT_SECRET_ARN:-}'
COGNITO_TEST_CREDENTIALS_SECRET_ARN='${COGNITO_TEST_CREDENTIALS_SECRET_ARN:-}'
COGNITO_DOMAIN='${COGNITO_DOMAIN:-${VITE_COGNITO_DOMAIN:-}}'
APP_BASE_PATH='/ports/8000'
OAUTH_REDIRECT_URI='${OAUTH_REDIRECT_URI:-}'
EOF

    chmod 600 "$REPO_PATH/.env"
    chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_PATH/.env"

    # Symlink for backend (avoid duplication)
    ln -sf "$REPO_PATH/.env" "$REPO_PATH/pellier/backend/.env" 2>/dev/null

    # .pgpass for psql CLI. The user's home directory is created by
    # `adduser` in bootstrap-environment.sh; we ensure it exists here
    # too in case Stage 2 ran before Stage 1 (defensive).
    PGPASS_DIR="/home/$CODE_EDITOR_USER"
    if [ ! -d "$PGPASS_DIR" ]; then
        mkdir -p "$PGPASS_DIR"
        chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$PGPASS_DIR"
    fi
    # Route every field through pgpass_escape, not just the password. The
    # master secret's ExcludeCharacters (MasterSecret.GenerateSecretString in
    # assets/pellier-database.yml, both Workshop Studio repos that consume
    # this source) excludes " @ / \ ' but NOT ':', so an unescaped colon in a
    # generated password silently shifts every later field and psql fails
    # auth against a .pgpass that looks correct. This is a per-deploy coin
    # flip: the password regenerates on every stack.
    printf '%s:%s:%s:%s:%s\n' \
        "$(pgpass_escape "$DB_HOST")" \
        "$(pgpass_escape "$DB_PORT")" \
        "$(pgpass_escape "$DB_NAME")" \
        "$(pgpass_escape "$DB_USER")" \
        "$(pgpass_escape "$DB_PASSWORD")" \
        > "$PGPASS_DIR/.pgpass"
    chmod 600 "$PGPASS_DIR/.pgpass"
    chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$PGPASS_DIR/.pgpass"

    # .psqlrc lets the guide teach plain `psql -f file.sql`: a lab script
    # stops at its first error, and results print without a pager, in bordered
    # tables that become one box per row when wider than the terminal. QUIET
    # keeps \pset from announcing itself every time psql starts. Automation
    # keeps passing -X and its own flags, so it never depends on this file.
    printf '%s\n' '\set QUIET 1' '\pset pager off' '\set ON_ERROR_STOP on' \
        '\pset border 2' '\pset linestyle unicode' '\pset expanded auto' '\unset QUIET' \
        > "$PGPASS_DIR/.psqlrc"
    chmod 644 "$PGPASS_DIR/.psqlrc"
    chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$PGPASS_DIR/.psqlrc"

    log "✅ Environment files created (.env, .pgpass, .psqlrc)"

else
    warn "Database credentials not available - skipping DB configuration"
fi

# Fix permissions
# Stage 2 may have replaced the source checkout. Revalidate the editor links.
python3.14 "$REPO_PATH/scripts/configure_participant_workspace.py" --repo "$REPO_PATH"
chown -R "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_PATH"

# Install workshop-wide Claude Code guidance without overwriting unrelated
# participant preferences. Re-running bootstrap replaces only this managed
# block, so the file is both idempotent and safe to extend.
CLAUDE_HOME="/home/$CODE_EDITOR_USER/.claude"
GLOBAL_CLAUDE="$CLAUDE_HOME/CLAUDE.md"
GLOBAL_CLAUDE_TMP=$(mktemp)
# Root creates this under umask 077: own it to the participant, or Claude Code
# stops on a Settings Error (EACCES) reading ~/.claude/settings.json.
install -d -o "$CODE_EDITOR_USER" -g "$CODE_EDITOR_USER" -m 0700 "$CLAUDE_HOME"

if [ -f "$GLOBAL_CLAUDE" ]; then
    awk '
        $0 == "<!-- PELLIER WORKSHOP GUIDANCE:START -->" { managed = 1; next }
        $0 == "<!-- PELLIER WORKSHOP GUIDANCE:END -->" { managed = 0; next }
        !managed { print }
    ' "$GLOBAL_CLAUDE" > "$GLOBAL_CLAUDE_TMP"
else
    : > "$GLOBAL_CLAUDE_TMP"
fi

cat >> "$GLOBAL_CLAUDE_TMP" << 'CLAUDEEOF'
<!-- PELLIER WORKSHOP GUIDANCE:START -->
# Pellier workshop guidance

- Read the repository `CLAUDE.md` and the nearest nested `CLAUDE.md` before editing.
- For Labs 1 to 4, including troubleshooting, follow Participant mode in the repository's `CLAUDE.md`.
- During the labs, do not inspect `solutions/`, `labs/*/solution/` or `takeaway/`.
- For a Build task (1B to 4B), name what the code must keep, then give one hint at a time. When the participant asks for the answer, the solution or the fix, in any words, give the finished lines for their marked region and the command that checks them.
- Help the participant interpret the output they share. Run a workshop command for them (a send, a check, the provided install, Fast track or Finish Lab N, a deploy or a reset) only when the participant asks, after naming it and what it changes; Claude Code asks them to approve it. Never run Git, install packages, change configuration or read credentials for them.
- `.claude/skills/*/SKILL.md` contains coding workflows. `skills/*/SKILL.md` contains Pellier runtime prompt overlays; do not treat runtime skills as coding instructions.
- Read `VOICE.md` before changing shopper-facing copy or model prompts.
- Never expose or commit credentials, tokens, customer data, or copied `.env` values. Do not copy account IDs, ARNs, or private endpoints into tracked files.
- Ask before destructive commands or changes outside the current repository.
<!-- PELLIER WORKSHOP GUIDANCE:END -->
CLAUDEEOF

install -o "$CODE_EDITOR_USER" -g "$CODE_EDITOR_USER" -m 0644 \
    "$GLOBAL_CLAUDE_TMP" "$GLOBAL_CLAUDE"
rm -f "$GLOBAL_CLAUDE_TMP"
log "✅ Participant Claude Code guidance installed at $GLOBAL_CLAUDE"

# ============================================================================
# STEP 4: VERIFY PYTHON DEPENDENCIES
# ============================================================================
# Stage 1 (bootstrap-environment.sh) already installed everything in
# pellier/backend/requirements.lock. Re-running the install here would
# either no-op (best case) or duplicate work without changing the
# environment. We just verify the critical packages reached
# /home/$CODE_EDITOR_USER/.local — if Stage 1's pip failed silently,
# we want to catch it here before the seeder runs and hits
# ModuleNotFoundError.
log "Verifying Python dependencies..."
if sudo -u "$CODE_EDITOR_USER" python3.14 -c "import boto3, fastapi, psycopg, strands, uvicorn" 2>/dev/null; then
    log "✅ Backend dependencies verified"
else
    warn "Some backend dependencies are missing — re-running pip install"
    if [ -f "$REPO_PATH/pellier/backend/requirements.lock" ]; then
        sudo -u "$CODE_EDITOR_USER" python3.14 -m pip install --user \
            --require-hashes -r "$REPO_PATH/pellier/backend/requirements.lock" 2>&1 \
            | tee -a /var/log/pellier-pip-install.log >/dev/null
        if sudo -u "$CODE_EDITOR_USER" python3.14 -c "import boto3, fastapi, psycopg, strands, uvicorn" 2>/dev/null; then
            log "✅ Backend dependencies recovered"
        else
            warn "Backend dependencies still missing after retry — pellier service will fail to start"
            warn "  see /var/log/pellier-pip-install.log"
        fi
    fi
fi

# ============================================================================
# STEP 7: INSTALL UV AND THE PARTICIPANT ENVIRONMENT (~60 sec)
# ============================================================================
# Participants run every lab script as `uv run scripts/...` from the repo
# root. There is no pyproject.toml there, so uv runs the script with the
# interpreter in $REPO_PATH/.venv: nothing to sync and no network. The .venv
# holds the same hash-locked requirements.lock as the service's environment.
# pellier/backend/pyproject.toml is the AgentCore Runtime bundle, not this.
# The uv pin is the version DAT438 tested; bump it deliberately, and with it
# workshop-start.sh's readiness check.
#
# numpy 1.26.4 has no Python 3.14 wheel, so the sync compiles it with Stage 1's
# gcc, gcc-c++ and python3.14-devel; on AL2023 arm64 the whole sync takes about
# 40 s (proved in an amazonlinux:2023 container, 2026-10-16).
#
# This is a required gate. The service runs from its own environment, so a box
# whose participant environment failed would otherwise pass the health gate
# and report success while every taught `uv run` command fails.
UV_VERSION="0.11.26"
UV_BIN="${PELLIER_UV_BIN:-/home/$CODE_EDITOR_USER/.local/bin/uv}"
VENV_LOG="${PELLIER_VENV_LOG:-/var/log/pellier-venv.log}"
# Run where participants run it: `uv run` from the repo root must use this
# .venv and import the lab stack. No quotes inside, so it nests in bash -c.
VENV_PROBE="import os, sys, boto3, fastapi, psycopg, strands, uvicorn; sys.exit(os.path.realpath(sys.prefix) != os.path.realpath(sys.argv[1]))"

uv_is_pinned() {
    sudo -u "$CODE_EDITOR_USER" "$UV_BIN" --version 2>/dev/null | grep -q "^uv $UV_VERSION\( \|$\)"
}

participant_uv_run_works() {
    sudo -u "$CODE_EDITOR_USER" bash -c "cd '$REPO_PATH' \
        && '$UV_BIN' run python -c '$VENV_PROBE' '$REPO_PATH/.venv'" >>"$VENV_LOG" 2>&1
}

build_participant_venv() {
    sudo -u "$CODE_EDITOR_USER" bash -c "cd '$REPO_PATH' \
        && '$UV_BIN' venv --clear --quiet --python /usr/bin/python3.14 .venv \
        && '$UV_BIN' pip sync --quiet --require-hashes --python .venv/bin/python \
            pellier/backend/requirements.lock" >>"$VENV_LOG" 2>&1 \
        && participant_uv_run_works
}

log "Installing uv $UV_VERSION..."
if ! uv_is_pinned; then
    sudo -u "$CODE_EDITOR_USER" bash -c "set -o pipefail; curl -LsSf https://astral.sh/uv/$UV_VERSION/install.sh | sh" >>"$VENV_LOG" 2>&1 || \
    sudo -u "$CODE_EDITOR_USER" python3.14 -m pip install --user "uv==$UV_VERSION" >>"$VENV_LOG" 2>&1 || true
fi
uv_is_pinned || fail "uv $UV_VERSION did not install, so no participant uv run command can work; see $VENV_LOG"
log "✅ uv $UV_VERSION installed"

log "Building the participant environment at $REPO_PATH/.venv..."
if ! build_participant_venv; then
    warn "The participant environment did not build; retrying once (see $VENV_LOG)"
    sleep "${PELLIER_VENV_RETRY_DELAY:-10}"
    build_participant_venv || fail "uv run from $REPO_PATH does not run $REPO_PATH/.venv with the lab packages, so no participant uv run command can work; see $VENV_LOG"
fi
log "✅ Participant environment ready: uv run uses $REPO_PATH/.venv"

# ============================================================================
# STEP 8: MCP CONFIG DIRECTORY & GENERATION
# ============================================================================
log "Setting up MCP configuration..."
mkdir -p "$REPO_PATH/pellier/config"
chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_PATH/pellier/config"

# Generate MCP config if database credentials are available
if [ -n "$DB_HOST" ] && [ -f "$REPO_PATH/pellier/backend/generate_mcp_config.py" ]; then
    cd "$REPO_PATH/pellier/backend"
    
    # Source .env file to get all variables
    if [ -f "$REPO_PATH/.env" ]; then
        set -a
        source "$REPO_PATH/.env"
        set +a
    fi
    
    # Verify required variables are set
    if [ -z "${DB_SECRET_ARN:-}" ] || [ -z "${DB_CLUSTER_ARN:-}" ]; then
        warn "Missing DB_SECRET_ARN or DB_CLUSTER_ARN - MCP config will be generated on backend startup"
    else
        # Generate MCP config with variables from .env
        sudo -u "$CODE_EDITOR_USER" bash -c "export DB_SECRET_ARN='$DB_SECRET_ARN' && \
            export DB_CLUSTER_ARN='$DB_CLUSTER_ARN' && \
            export DB_NAME='$DB_NAME' && \
            export AWS_REGION='$AWS_REGION' && \
            python3.14 generate_mcp_config.py" 2>&1 | tee /var/log/mcp-config-generation.log
        
        if [ -f "$REPO_PATH/pellier/config/mcp-server-config.json" ]; then
            log "✅ MCP config generated at pellier/config/mcp-server-config.json"
            log "   MCP reference ready: awslabs.postgres-mcp-server via uvx"
        else
            warn "MCP config generation failed - will be generated on backend startup"
        fi
    fi
    cd "$REPO_PATH"
else
    log "ℹ️  MCP config will be generated on backend startup"
fi

# ============================================================================
# STEP 8b: BEDROCK MODEL-ACCESS PREFLIGHT (~10 sec)
# ============================================================================
# Fail fast and loud if the runtime models aren't enabled in this account.
# Without this, a missing grant surfaces much later as an empty storefront
# or a dead chat turn mid-session. Cohere Embed v4 is hard-required because
# every shopper query is embedded live before the pgvector search (the cache
# only covers the catalog corpus). The same preflight also resolves the
# independent Claude Code CLI model for the workshop coach.
log "Preflight: checking Bedrock model access (${AWS_REGION})..."
if [ -f "$REPO_PATH/scripts/check_model_access.py" ]; then
    if sudo -u "$CODE_EDITOR_USER" bash -c "
        export AWS_REGION='${AWS_REGION:-us-east-1}'
        cd '$REPO_PATH'
        python3.14 scripts/check_model_access.py --write-env '$REPO_PATH/pellier/backend/.env'
    " 2>&1 | tee /var/log/model-access-preflight.log; then
        log "✅ Bedrock model-access preflight passed"
    else
        warn "❌ Bedrock model-access preflight FAILED — required models not enabled."
        warn "   See /var/log/model-access-preflight.log and enable models at:"
        warn "   https://console.aws.amazon.com/bedrock/home#/modelaccess"
        warn "   Continuing bootstrap so the IDE is usable, but the session will"
        warn "   not work until model access is granted and the seed is re-run."
    fi
else
    warn "check_model_access.py not found — skipping model preflight"
fi

# ============================================================================
# STEP 9-10: PARALLEL FRONTEND + DATABASE (~8 min vs 8.5 min)
# ============================================================================
log "Setting up frontend and database (parallel)..."

setup_frontend() {
    if [ -d "$REPO_PATH/pellier/frontend" ]; then
        cd "$REPO_PATH/pellier/frontend"
        # npm ci is reproducible (uses package-lock.json verbatim) and
        # fails loudly when the lock is out of sync — the right behavior
        # for a controlled workshop env. Output goes to a log file, not
        # /dev/null, so install failures aren't invisible.
        if [ -f package-lock.json ]; then
            # Bootstrap runs as root and owns this log; npm runs as the participant.
            # shellcheck disable=SC2024
            sudo -u "$CODE_EDITOR_USER" npm ci \
                >> /var/log/pellier-npm-install.log 2>&1
        else
            warn "package-lock.json missing — falling back to npm install"
            # shellcheck disable=SC2024
            sudo -u "$CODE_EDITOR_USER" npm install \
                >> /var/log/pellier-npm-install.log 2>&1
        fi
    fi
}

setup_database() {
    if [ -n "$DB_HOST" ] && [ -f "$REPO_PATH/scripts/seed_pellier_catalog.py" ]; then
        cd "$REPO_PATH"
        export DB_HOST DB_PORT DB_NAME DB_USER DB_PASSWORD AWS_REGION
        export ASSETS_BUCKET_NAME ASSETS_BUCKET_PREFIX
        export DATABASE_URL="postgresql://$DB_USER:$DB_PASSWORD@$DB_HOST:$DB_PORT/$DB_NAME"

        if ! command -v psql >/dev/null 2>&1; then
            warn "psql is not installed or not on PATH — database setup cannot run"
            return 1
        fi

        # A psql client older than the server prints a version warning at the top
        # of every interactive session, and the guide's terminal captures show it.
        local client_major server_num server_major
        client_major="$(psql --version | sed -E 's/^psql \(PostgreSQL\) ([0-9]+).*/\1/')"
        server_num="$(env PGPASSWORD="$DB_PASSWORD" psql -X -At -h "$DB_HOST" -p "$DB_PORT" \
            -U "$DB_USER" -d "$DB_NAME" -c "SHOW server_version_num" 2>/dev/null || true)"
        if [[ "$client_major" =~ ^[0-9]+$ ]] && [[ "$server_num" =~ ^[0-9]+$ ]]; then
            server_major=$(( server_num / 10000 ))
            if [ "$client_major" -ge "$server_major" ]; then
                log "✅ psql client $client_major is at least the server's major ($server_major)"
            else
                warn "psql $client_major < server $server_major: install postgresql$server_major"
            fi
        else
            warn "could not compare psql ('$client_major') with the server ('$server_num')"
        fi

        # ---- 1-3. The schema, the catalog, then the seed that reads it.
        # scripts/setup/database-setup.sh owns the sequence and its ordering
        # rationale; the fresh-setup test harness runs the same script against
        # PostgreSQL 18 with pgvector. ----
        #
        # Must run as $CODE_EDITOR_USER: the script runs the catalog seeder,
        # and psycopg is installed via `pip install --user` for that user in
        # Stage 1, so root's python3.14 cannot import it. Without sudo -u the
        # seeder dies with ModuleNotFoundError and the catalog stays empty, and
        # the seed that follows refuses a catalog without 50000 products. psql runs
        # as that user too and authenticates with PGPASSWORD, as it did as root.
        # The master password and the URL that embeds it go in on stdin: sudo
        # writes its whole command line, env NAME=value pairs included, to the
        # journal, and --preserve-env records the values too (sudo 1.9.15 on
        # the 2026-10-24 event). The child reads each with read -r, taken
        # literally and never parsed by a shell, so a ' or \ in the generated
        # password cannot break out of quoting. (The master secret's
        # ExcludeCharacters excludes " @ / \ ' today — see
        # MasterSecret.GenerateSecretString in assets/pellier-database.yml,
        # both Workshop Studio repos — but this site does not depend on it.)
        printf '%s\n%s\n' "$DB_PASSWORD" "$DATABASE_URL" | sudo -u "$CODE_EDITOR_USER" env \
            DB_HOST="$DB_HOST" DB_PORT="$DB_PORT" DB_NAME="$DB_NAME" \
            DB_USER="$DB_USER" AWS_REGION="$AWS_REGION" \
            ASSETS_BUCKET_NAME="${ASSETS_BUCKET_NAME:-}" \
            ASSETS_BUCKET_PREFIX="${ASSETS_BUCKET_PREFIX:-}" \
            PYTHON=python3.14 REPO="$REPO_PATH" \
            bash -c 'IFS= read -r DB_PASSWORD && IFS= read -r DATABASE_URL &&
                export DB_PASSWORD DATABASE_URL &&
                exec bash "$REPO/scripts/setup/database-setup.sh" < /dev/null' \
            2>&1 | tee /var/log/database-setup.log
        local setup_rc=${PIPESTATUS[1]}
        if [ "$setup_rc" -ne 0 ]; then
            warn "Database setup failed (rc=$setup_rc) — see /var/log/database-setup.log"
            return "$setup_rc"
        fi

        return 0
    fi
    return 1
}

setup_frontend & PID_FE=$!
setup_database & PID_DB=$!
FRONTEND_SETUP_OK=true
wait "$PID_FE" || FRONTEND_SETUP_OK=false
if wait "$PID_DB"; then
    log "✅ Database setup complete (ten tables, 50000 products, the seed)"
else
    # Stop before later application/managed milestones can overwrite FAILED.
    fail "Database setup failed; see /var/log/database-setup.log"
fi
if [ "$FRONTEND_SETUP_OK" = "true" ]; then
    log "✅ Frontend dependencies installed"
else
    fail "Frontend dependency installation failed; see /var/log/pellier-npm-install.log"
fi

# Verify the participant connection after database setup has finished and Aurora
# is accepting SQL. A probe before setup can time out while the cluster wakes.
# The clean environment deliberately omits PGPASSWORD: this proves .pgpass and
# the same TLS connection that participants use in every SQL lab.
if sudo -u "$CODE_EDITOR_USER" env -i \
        HOME="$PGPASS_DIR" \
        PATH="/usr/bin:/bin" \
        PGHOST="$DB_HOST" PGPORT="$DB_PORT" \
        PGUSER="$DB_USER" PGDATABASE="$DB_NAME" \
        PGSSLMODE=require PGCONNECT_TIMEOUT=15 \
        psql -X -Atc 'SELECT 1' >/dev/null 2>&1; then
    log "✅ Participant psql reaches Aurora over TLS via .pgpass"
elif [ "$WORKSHOP_FORMAT" = "governed" ]; then
    fail "Participant psql could not reach Aurora after database setup; check .pgpass and connectivity"
else
    warn "Participant psql could not reach Aurora after database setup"
fi

# ============================================================================
# Memory is created once in STEP 16 as part of the same AgentCore CLI project
# as Runtime, Gateway, targets, and Policy. Data-plane seed events are added
# only after the CLI-managed Memory and USER_PREFERENCE strategy are ACTIVE.

# ============================================================================
# STEP 11: CREATE START SCRIPTS (~5 sec)
# ============================================================================
log "Creating start scripts..."

# Single-process model: FastAPI on :8000 serves both /api/* and the
# built SPA. The legacy start-frontend.sh / http-server on 5173 is
# gone — attendees point their browser at /ports/8000/* only.
# Single source of truth for the restart command is
# scripts/start-backend-builders.sh (safe `set -a; source .env` env
# loading — avoids the unquoted-env word-splitting bug that bit us with
# special chars in DB passwords). This convenience wrapper just delegates
# so there is exactly ONE definition of "how the backend restarts".
cat > "$REPO_PATH/pellier/start-backend.sh" << EOF
#!/bin/bash
# Convenience wrapper — delegates to the canonical builders start script.
# Do not duplicate the uvicorn invocation here; edit
# scripts/start-backend-builders.sh instead.
exec "$REPO_PATH/scripts/start-backend-builders.sh" "\$@"
EOF

chmod +x "$REPO_PATH/pellier/start-backend.sh"
chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_PATH/pellier/start-backend.sh"
log "✅ Start scripts created"

# ============================================================================
# STEP 12: BASH ENVIRONMENT (~5 sec)
# ============================================================================
log "Configuring bash environment..."

# Managed block, not a bare `cat >>`. A second bootstrap run (a stack
# update, or a manual re-run to recover from a failed step) used to
# duplicate every export and alias below verbatim. Stripping any
# previously-installed block before re-appending makes this idempotent.
# Reference pattern: setup_code_editor_bashrc() and its atomic_write helper in
# self-service-workshop-on-pgvector-for-generative-ai-use-cases/assets/prereq.sh
# (~line 492 and ~line 876) — adapted here rather than copied verbatim.
BASHRC="/home/$CODE_EDITOR_USER/.bashrc"
BASHRC_BEGIN='# BEGIN PELLIER WORKSHOP ENV'
BASHRC_END='# END PELLIER WORKSHOP ENV'
BASHRC_TMP="${BASHRC}.tmp.$$"

if [ -f "$BASHRC" ]; then
    awk -v b="$BASHRC_BEGIN" -v e="$BASHRC_END" '
        $0 == b { inblock = 1; next }
        $0 == e { inblock = 0; next }
        !inblock { print }
    ' "$BASHRC" > "$BASHRC_TMP"
else
    : > "$BASHRC_TMP"
fi

{
printf '%s\n' "$BASHRC_BEGIN"
cat << 'EOF'

# ============================================================================
# Pellier Workshop Environment
# ============================================================================

# Readable colored prompt (matches the dat403 workshop look): bold-green
# user, bold-blue path, then reset to default (light) for the $ and
# everything you type. The green/white contrast makes the active command
# line easy to find when scrolling back through output during the lab.
export PS1='\[\033[01;32m\]\u:\[\033[01;34m\]\w\[\033[00m\]\$ '

if [ -f /workshop/sample-pellier-agentic-search-apg/.env ]; then
    set -a
    source /workshop/sample-pellier-agentic-search-apg/.env
    set +a

    # Explicitly export PostgreSQL variables for psql
    export PGHOST
    export PGPORT
    export PGUSER
    export PGDATABASE
    # PGPASSWORD is deliberately NOT exported here. .pgpass (written by
    # bootstrap-labs.sh, mode 0600, fields escaped via pgpass_escape) is what
    # psql actually uses; exporting the password too would leak it into every
    # child process's environment for no benefit, and would mask a broken
    # .pgpass instead of surfacing it — the whole point of the participant
    # env -i proof run during bootstrap.
    # Aurora accepts TLS but does not force it unless rds.force_ssl is set, so
    # ask for it here rather than relying on the cluster parameter group.
    export PGSSLMODE=require
fi

# Workshop Navigation Aliases
alias workshop='cd /workshop/sample-pellier-agentic-search-apg'
alias pellier='cd /workshop/sample-pellier-agentic-search-apg/pellier'
alias backend='cd /workshop/sample-pellier-agentic-search-apg/pellier/backend'
alias frontend='cd /workshop/sample-pellier-agentic-search-apg/pellier/frontend'

# One-shot readiness check (catalog / warehouse / memory id / runtime / health)
alias health='bash /workshop/sample-pellier-agentic-search-apg/scripts/health-gate.sh'

# What this run has proved, one line per task, read from the database and the
# source the labs changed. Also the fastest table-lead diagnostic: each line
# says what to look at next, and "no row yet" and "could not look" are
# different states.
alias evidence='python3.14 /workshop/sample-pellier-agentic-search-apg/scripts/workshop_evidence.py'

# AgentCore CLI (pinned 0.29.0). Labs inspect the managed resources, then add,
# validate, deploy, and remove one participant Cedar policy in the same
# declarative project. A FUNCTION (not an alias) ensures every command runs
# from the project root that owns agentcore/.cli/deployed-state.json.
# It cd's into the deployed project root so the CLI finds
# agentcore/.cli/deployed-state.json from wherever you are, prefers the
# global binary warmed at bootstrap (no registry call), and falls back to the
# pinned npx form if the global install is missing. The app and authenticated
# CLI probes both preserve the workshop's Cognito bearer-token contract.
# The pinned release contract. A fresh deployment must be reproducible no matter
# what happens to be installed on the box, so the pin is ENFORCED rather than
# merely preferred.
AGENTCORE_CLI_PINNED_VERSION="0.29.0"

# Resolve the AgentCore CLI, honouring the pin.
#
# An unrelated global version must not silently replace the workshop's tested
# CLI. Command and generated-project contracts can change between releases.
#
# Order: use a global binary ONLY if its version matches exactly; otherwise fall
# back to the pinned npx invocation. The effective version is printed into
# bootstrap evidence either way, so a deploy can always be attributed.
_agentcore_resolve() {
    local bin observed
    if bin="$(type -P agentcore)"; then
        observed="$("$bin" --version 2>/dev/null | tr -d '[:space:]')"
        if [ "$observed" = "$AGENTCORE_CLI_PINNED_VERSION" ]; then
            printf 'binary\t%s\t%s\n' "$bin" "$observed"
            return 0
        fi
        printf 'pinned\tnpx\t%s (ignoring global %s at %s)\n' \
            "$AGENTCORE_CLI_PINNED_VERSION" "${observed:-unreadable}" "$bin"
        return 0
    fi
    printf 'pinned\tnpx\t%s (no global binary)\n' "$AGENTCORE_CLI_PINNED_VERSION"
}

agentcore() {
    local resolution source effective repo project_dir
    repo="${PELLIER_REPO:-/workshop/sample-pellier-agentic-search-apg}"
    project_dir="$(python3.14 "$repo/scripts/deploy/resolve_agentcore_identity.py" \
      --repo "$repo" --field project-root)" || return 1
    resolution="$(_agentcore_resolve)"
    source="$(printf '%s' "$resolution" | cut -f1)"
    effective="$(printf '%s' "$resolution" | cut -f3-)"
    # stderr, so `agentcore ... --json` output stays parseable; the bootstrap's log()
    # does not exist in the participant's shell.
    printf 'AgentCore CLI: %s %s\n' "$source" "$effective" >&2
    (
      # Pellier uses this variable for an ARN; the CLI requires an endpoint alias.
      export AGENTCORE_RUNTIME_ENDPOINT=DEFAULT
      cd "$project_dir" 2>/dev/null \
        && if [ "$source" = "binary" ]; then
               "$(printf '%s' "$resolution" | cut -f2)" "$@"
           else
               npx -y "@aws/agentcore@${AGENTCORE_CLI_PINNED_VERSION}" "$@"
           fi )
        # type -P, NOT command -v: command -v matches THIS function (always
        # true), then `command agentcore` finds no binary when the global npm
        # install was skipped -> "command not found" instead of the npx
        # fallback (box-verified 2026-06-12). type -P searches PATH only.
}

# Pellier service shortcuts — see FORMAT_ALIASES below (workshop vs builders).

# Database Shortcut (psql uses PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE from .env)
alias psql='psql'

# AWS Region for boto3
export AWS_DEFAULT_REGION=${AWS_REGION:-us-east-1}

# Claude Code CLI → Amazon Bedrock for the workshop coach.
# CLAUDE_CODE_USE_BEDROCK=1 makes the CLI authenticate through THIS box's IAM
# instance role (the same ambient-credential chain psql/boto3/agentcore already
# use) — no Anthropic API key, no per-participant login, nothing to paste.
# Model: pin global Sonnet 5.5 explicitly. The model-access preflight verifies
# this same profile for app routing/reporting and the participant CLI lane.
# A floating alias could move to an untested model independently of this release.
export CLAUDE_CODE_USE_BEDROCK=1
export ANTHROPIC_MODEL=${ANTHROPIC_MODEL:-global.anthropic.claude-sonnet-5-5}
# The CLI also calls an Opus model and a fast model of its own (on first start and for
# background work); left unset, it picks unpinned us.* profiles. Pin both to profiles the
# model preflight proved for this account: its Opus slot follows BEDROCK_OPUS_MODEL from
# .env, which the preflight sets to Sonnet 5.5 on an account denied Opus, and the fast slot
# is Sonnet 5.5, because event accounts are not approved for Haiku. The managed settings
# (bootstrap-environment.sh) keep /model to Sonnet 5.5 and Opus 5.5, so this slot is
# background work only and never a picker row.
export ANTHROPIC_DEFAULT_OPUS_MODEL=${BEDROCK_OPUS_MODEL:-global.anthropic.claude-opus-5-5}
export ANTHROPIC_DEFAULT_HAIKU_MODEL=global.anthropic.claude-sonnet-5-5
export AWS_REGION=${AWS_REGION:-us-east-1}
# The CLI is installed globally as root (/usr/bin/claude) but runs as the
# participant user, so its auto-updater can't write the root-owned npm prefix
# and warns once at startup ("Auto-update failed: no write permission..."). The
# warning is harmless, but this composite flag suppresses it at the source by
# disabling all non-essential phone-home (auto-updater + telemetry + error
# reporting + feedback) — the right posture for a root-managed workshop box.
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
# Started in a VS Code terminal, the CLI installs its editor extension from the
# gallery at whatever version is newest that day (2.1.329 beside the 2.1.316
# CLI on the 2026-11-20 event). Code Editor's extensions are pinned by exact
# version, and the guide uses Claude Code in the terminal only, so keep the
# set as bootstrap installed it.
export CLAUDE_CODE_IDE_SKIP_AUTO_INSTALL=1

# Ensure uv is in PATH (required for MCP)
export PATH="/opt/pellier/bin:$HOME/.local/bin:$PATH"

# Auto-navigate to workshop directory on terminal open
if [ "$PWD" = "$HOME" ] || [ "$PWD" = "/workshop" ]; then
    cd /workshop/sample-pellier-agentic-search-apg 2>/dev/null || true
fi
EOF
# Format-specific aliases (builders: no sudo; workshop: systemctl — passwordless via STEP 14 sudoers)
# Both formats run the backend via the pellier systemd unit (builders gets
# --reload baked into ExecStart). The backend is ALWAYS running, so
# `start-backend` is really "restart" and most participants never need it.
# `rebuild-frontend` is only for the rare .tsx edit (the lab is backend Python).
cat << 'ALS'
# --- Pellier aliases (systemd unit ``pellier``, serves SPA + /api on :8000) ---
# Backend runs automatically and (builders) reloads on .py save — you normally
# never run these. Restart only if you want a clean bounce.
alias start-backend='sudo systemctl restart pellier && journalctl -fu pellier --no-pager'
alias rebuild-frontend='bash /workshop/sample-pellier-agentic-search-apg/scripts/rebuild-frontend-builders.sh'
alias reset-governed='bash /workshop/sample-pellier-agentic-search-apg/scripts/reset-governed-workshop.sh'
# One word per lab entry point. `workshop-start` checks the box before Lab 1,
# `lab3-start` switches the storefront to the managed rail and proves it, and
# `doctor --lab N` names the prerequisite a stuck participant has not met.
alias workshop-start='bash /workshop/sample-pellier-agentic-search-apg/scripts/workshop-start.sh'
alias lab3-start='bash /workshop/sample-pellier-agentic-search-apg/scripts/lab3-start.sh'
alias doctor='python3.14 /workshop/sample-pellier-agentic-search-apg/scripts/workshop_doctor.py'
ALS
printf '%s\n' "$BASHRC_END"
} >> "$BASHRC_TMP"

mv "$BASHRC_TMP" "$BASHRC"
chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$BASHRC"
chmod 644 "$BASHRC"

log "✅ Bash environment configured (.bashrc updated with psql support)"

# ============================================================================
# STEP 13: FINAL VERIFICATION
# ============================================================================
log "Performing final verification..."

# Verify database setup
if [ -n "$DB_HOST" ]; then
    PRODUCT_COUNT=$(PGPASSWORD="$DB_PASSWORD" psql -X -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -t -c "SELECT COUNT(*) FROM pellier.product_catalog;" 2>/dev/null | xargs || echo "0")
    if [ "$PRODUCT_COUNT" -gt 0 ]; then
        log "✅ Database verified ($PRODUCT_COUNT products)"
    else
        warn "⚠️  Database may not be set up correctly (0 products found)"
    fi

    WAREHOUSE_ROWS=$(PGPASSWORD="$DB_PASSWORD" psql -X -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -t -c "SELECT COUNT(*) FROM pellier.warehouse_inventory;" 2>/dev/null | xargs || echo "0")
    if [ "$WAREHOUSE_ROWS" -gt 0 ]; then
        log "✅ Warehouse inventory verified ($WAREHOUSE_ROWS rows)"
    else
        warn "⚠️  Warehouse inventory missing — check_stock task will not land"
    fi
fi

# Verify Python packages
if sudo -u "$CODE_EDITOR_USER" python3.14 -c "import fastapi, strands, uvicorn" 2>/dev/null; then
    log "✅ Pellier Backend dependencies verified"
else
    warn "⚠️  Some Pellier Backend dependencies may be missing"
fi

# ============================================================================
# STEP 13b: CLOUDWATCH TRANSACTION SEARCH (observability prerequisite)
# ============================================================================
# The governed workshop reconstructs one agent turn from CloudWatch spans plus
# Aurora evidence. Spans only reach CloudWatch once Transaction Search routes
# trace segments to CloudWatch Logs, and AWS requires that to be enabled
# BEFORE the OTLP traces endpoint will accept data.
#
# Idempotent by design: this checks first and only mutates what is missing, so
# re-running bootstrap on an account that already has it is a no-op.
#
# Governed provisioning first checks ownership and protects both shared log
# groups, then captures the previous Transaction Search settings in its cleanup
# receipt. Starting activation here would bypass that preflight and can create
# account-wide destinations before the provisioner can establish ownership.
if [ "${WORKSHOP_FORMAT:-governed}" = "governed" ]; then
    log "Deferring Transaction Search configuration to managed provisioning and its ownership checks"
else
# Other formats keep their optional early activation path. An accepted update
# alone does not prove span delivery.
log "Verifying CloudWatch Transaction Search..."

TS_DESIRED_SAMPLING=100

ts_account_id="$(aws sts get-caller-identity --query Account --output text 2>/dev/null || echo "")"

if [ -z "$ts_account_id" ]; then
    warn "⚠️  Transaction Search: no AWS credentials resolved — skipping."
    warn "    Observability proof will read: unavailable (credentials)"
else
    # 1. Resource policy so X-Ray may write spans into CloudWatch Logs.
    if aws logs describe-resource-policies --region "$AWS_REGION" \
        --query "resourcePolicies[?policyName=='TransactionSearchXRayAccess'].policyName" \
        --output text 2>/dev/null | grep -q "TransactionSearchXRayAccess"; then
        log "✅ Transaction Search resource policy present"
    else
        log "Creating Transaction Search resource policy..."
        if aws logs put-resource-policy \
            --region "$AWS_REGION" \
            --policy-name TransactionSearchXRayAccess \
            --policy-document "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Sid\":\"TransactionSearchXRayAccess\",\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"xray.amazonaws.com\"},\"Action\":\"logs:PutLogEvents\",\"Resource\":[\"arn:aws:logs:${AWS_REGION}:${ts_account_id}:log-group:aws/spans:*\",\"arn:aws:logs:${AWS_REGION}:${ts_account_id}:log-group:/aws/application-signals/data:*\"],\"Condition\":{\"ArnLike\":{\"aws:SourceArn\":\"arn:aws:xray:${AWS_REGION}:${ts_account_id}:*\"},\"StringEquals\":{\"aws:SourceAccount\":\"${ts_account_id}\"}}}]}" \
            >/dev/null 2>&1; then
            log "✅ Transaction Search resource policy created"
        else
            warn "⚠️  Could not create Transaction Search resource policy (needs logs:PutResourcePolicy)"
        fi
    fi

    # 2. Route trace segments to CloudWatch Logs. This is the actual switch.
    ts_destination="$(aws xray get-trace-segment-destination --region "$AWS_REGION" \
        --query Destination --output text 2>/dev/null || echo "")"
    ts_status="$(aws xray get-trace-segment-destination --region "$AWS_REGION" \
        --query Status --output text 2>/dev/null || echo "")"

    if [ "$ts_destination" = "CloudWatchLogs" ] && [ "$ts_status" = "ACTIVE" ]; then
        log "✅ Transaction Search active (destination=CloudWatchLogs)"
    elif [ "$ts_destination" = "CloudWatchLogs" ]; then
        log "Transaction Search activation in progress (status=${ts_status:-UNKNOWN}); managed provisioning will wait for ACTIVE"
    else
        log "Enabling Transaction Search (destination=CloudWatchLogs)..."
        # Capture the API error rather than discarding it. On a fresh account this
        # warned "needs xray:UpdateTraceSegmentDestination" while the instance role
        # already granted that action, so the guessed cause sent the next reader to the
        # wrong place and the real error was gone. Managed provisioning below
        # enforces this prerequisite for governed readiness.
        ts_err="$(aws xray update-trace-segment-destination \
            --region "$AWS_REGION" --destination CloudWatchLogs 2>&1 >/dev/null)" \
            && ts_rc=0 || ts_rc=$?
        if [ "${ts_rc:-1}" -eq 0 ]; then
            log "Transaction Search activation requested; managed provisioning will wait for ACTIVE"
        else
            warn "⚠️  Could not enable Transaction Search; observability proof will read: unavailable"
            warn "    aws xray update-trace-segment-destination said: ${ts_err:-<no output>}"
        fi
    fi

    # 3. Index every workshop span. Participant proof must be deterministic, so
    #    probabilistic sampling below 100% is not acceptable here even though
    #    production guidance differs.
    ts_sampling="$(aws xray get-indexing-rules --region "$AWS_REGION" \
        --query "IndexingRules[?Name=='Default'].Rule.Probabilistic.DesiredSamplingPercentage | [0]" \
        --output text 2>/dev/null || echo "")"

    if [ "${ts_sampling%.*}" = "$TS_DESIRED_SAMPLING" ]; then
        log "✅ Span indexing at ${TS_DESIRED_SAMPLING}% (deterministic capture)"
    else
        log "Setting span indexing to ${TS_DESIRED_SAMPLING}% (was: ${ts_sampling:-unset})..."
        idx_err="$(aws xray update-indexing-rule --region "$AWS_REGION" --name "Default" \
            --rule "{\"Probabilistic\":{\"DesiredSamplingPercentage\":${TS_DESIRED_SAMPLING}}}" \
            2>&1 >/dev/null)" && idx_rc=0 || idx_rc=$?
        if [ "${idx_rc:-1}" -eq 0 ]; then
            log "✅ Span indexing set to ${TS_DESIRED_SAMPLING}%"
        else
            warn "⚠️  Could not set span indexing to ${TS_DESIRED_SAMPLING}% — workshop turns may not all be indexed"
            warn "    aws xray update-indexing-rule said: ${idx_err:-<no output>}"
            warn "    Check xray:GetIndexingRules and xray:UpdateIndexingRule permissions on the instance role."
        fi
    fi
fi
fi  # Non-governed Transaction Search setup.

# ============================================================================
# STEP 14: AUTO-START PELLIER SERVICE (single-process, port 8000)
# ============================================================================
# Single systemd service. FastAPI serves:
#   - the built SPA at /, /operator, /storyboard, /product/*, ...
#   - the API at /api/*
#   - self-hosted fonts + hashed bundles at /assets/*, /fonts/*
#
# One port, one process, one unit to troubleshoot. Drop-in migration
# from the earlier two/three-service layout: after running this
# bootstrap on a host that had pellier-{backend,frontend,frontend-watcher}
# services, those are stopped + disabled below so there's no port-5173
# collision at restart.
log "Creating pellier auto-start service (single process, port 8000)..."

# Cleanup of the legacy two/three-service layout. Safe to run
# unconditionally — absent services return non-zero and we swallow.
systemctl stop pellier-backend pellier-frontend pellier-frontend-watcher 2>/dev/null || true
systemctl disable pellier-backend pellier-frontend pellier-frontend-watcher 2>/dev/null || true
rm -f /etc/systemd/system/pellier-backend.service \
      /etc/systemd/system/pellier-frontend.service \
      /etc/systemd/system/pellier-frontend-watcher.service

# --- pellier.service: build frontend (best-effort), then run python -m uvicorn ---
#
# ONE unit for BOTH formats. The only per-format difference is whether
# uvicorn carries --reload: builders participants edit .py files and want
# live restarts on save; workshop format runs static. Everything else —
# Restart=always, boot-survival, best-effort frontend build — is identical.
#
# RELOAD_ARGS is computed here so there is a single heredoc, not two.
# --reload-dir pins the watch to the backend dir (avoids watching
# frontend/node_modules and re-triggering on dist/ writes).
if [ "${WORKSHOP_FORMAT}" = "builders" ] || [ "${WORKSHOP_FORMAT}" = "governed" ]; then
    UVICORN_RELOAD_ARGS="--reload --reload-dir $REPO_PATH/pellier/backend"
else
    UVICORN_RELOAD_ARGS=""
fi

cat > /etc/systemd/system/pellier.service << EOF
[Unit]
Description=Pellier (FastAPI + built SPA on :8000)
After=network.target

[Service]
Type=simple
User=$CODE_EDITOR_USER
Group=$CODE_EDITOR_USER
WorkingDirectory=$REPO_PATH/pellier/backend
EnvironmentFile=$REPO_PATH/.env
# lab3-start.sh prefers /etc/pellier/run.env for the managed-rail switch
# and falls back to the repo .env when
# that path is not writable. Load it after .env so a value written there
# reaches the service instead of being silently ignored; '-' tolerates
# its absence.
EnvironmentFile=-/etc/pellier/run.env
Environment=PATH=/opt/pellier/bin:/home/$CODE_EDITOR_USER/.local/bin:/usr/local/bin:/usr/bin:/bin
Environment=HOME=/home/$CODE_EDITOR_USER
Environment=PYTHONUNBUFFERED=1
# VITE_BASE_PATH is baked into the built bundle so asset URLs match
# the browser workspace /ports/8000/* reverse-proxy prefix.
Environment=VITE_BASE_PATH=/ports/8000/
# ExecStartPre is BEST-EFFORT (leading '-' tells systemd to ignore a
# non-zero exit; '|| true' keeps the bash -c itself at 0). A frontend
# build failure must NEVER block the backend: app.py serves /api/* even
# when dist/ is absent (the SPA 404s with a clear log line). This is the
# fix for the prior failure mode where an unguarded npm run build under
# set -e aborted bootstrap before uvicorn ever started. The build runs only
# when the bundle is not current (about 13 s each time; no lab edits the
# frontend), so a restart for a lab edit waits for the backend alone.
ExecStartPre=-/bin/bash -c 'cd $REPO_PATH/pellier/backend && python3.14 generate_mcp_config.py 2>/dev/null || true'
ExecStartPre=-/bin/bash -c 'bash $REPO_PATH/scripts/build-frontend-if-changed.sh $REPO_PATH/pellier/frontend || true'
# An open Ask Pellier panel holds GET /api/chat/watch open, and uvicorn waits for open
# connections when it stops. Without this limit every restart with the panel open took the
# unit's 90 s stop timeout and ended in SIGKILL (test event, 2026-11-09): 90.2 s, against 3.3 s
# with it.
ExecStart=/usr/bin/python3.14 -m uvicorn app:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 3 $UVICORN_RELOAD_ARGS
Restart=always
RestartSec=3
StandardOutput=append:/tmp/pellier/uvicorn.log
StandardError=append:/tmp/pellier/uvicorn.log

[Install]
WantedBy=multi-user.target
EOF

# Let the workshop user restart the pellier unit without an interactive
# sudo password (rebuild-frontend / start-backend use systemctl).
SYSTEMCTL_BIN="$(command -v systemctl 2>/dev/null || echo /usr/bin/systemctl)"
SUDOERS_FILE="/etc/sudoers.d/99-pellier-systemctl-${CODE_EDITOR_USER}"
if printf '%s\n' \
    "${CODE_EDITOR_USER} ALL=(ALL) NOPASSWD: ${SYSTEMCTL_BIN} start pellier, ${SYSTEMCTL_BIN} stop pellier, ${SYSTEMCTL_BIN} restart pellier, ${SYSTEMCTL_BIN} is-active pellier, ${SYSTEMCTL_BIN} status pellier" \
    >"$SUDOERS_FILE" 2>/dev/null; then
    chmod 440 "$SUDOERS_FILE"
    if visudo -c -f "$SUDOERS_FILE" >/dev/null 2>&1; then
        log "✅ Passwordless systemctl for unit pellier (${CODE_EDITOR_USER})"
    else
        warn "sudoers drop-in failed visudo check — removing $SUDOERS_FILE"
        rm -f "$SUDOERS_FILE"
    fi
else
    warn "Could not write sudoers drop-in at $SUDOERS_FILE"
fi

# Create log directory. /tmp is memory-backed on AL2023, so the directory
# vanishes on stop/start and the unit would fail with 209/STDOUT. A
# tmpfiles.d rule recreates it on every boot before pellier.service starts.
printf 'd /tmp/pellier 0755 %s %s -\n' "$CODE_EDITOR_USER" "$CODE_EDITOR_USER" \
    >/etc/tmpfiles.d/pellier.conf
chmod 644 /etc/tmpfiles.d/pellier.conf
systemd-tmpfiles --create /etc/tmpfiles.d/pellier.conf
mkdir -p /tmp/pellier
chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" /tmp/pellier

# Enable + start the single service for BOTH formats. builders gets
# --reload (baked into ExecStart above); workshop runs static. The
# frontend build is best-effort inside ExecStartPre, so the backend
# always comes up on :8000 even if the build or AgentCore provisioning
# fails. No format branch, no separate nohup path.
systemctl daemon-reload
systemctl enable pellier
systemctl start pellier

# Verify it answers, not merely that systemd spawned it. ExecStartPre builds the
# frontend first, so the unit sits in "activating" for the length of a Vite
# build before uvicorn binds :8000; `is-active` after a fixed sleep read that as
# a failed start. APP_READY is recorded only once /api/health reports healthy,
# which is the same probe the health gate and the reset use.
APP_HEALTH_OK=false
for _attempt in {1..150}; do
    if curl -fs --max-time 3 http://localhost:8000/api/health 2>/dev/null \
        | grep -q '"status".*"healthy"'; then
        APP_HEALTH_OK=true
        break
    fi
    sleep 2
done
if [ "$APP_HEALTH_OK" = true ]; then
    log "✅ pellier service answers /api/health (port 8000, serves SPA + /api)"
    set_provision_state APP_READY
else
    warn "pellier service did not answer /api/health as healthy within 300s; check: journalctl -u pellier"
fi

log "✅ Auto-start service configured"
log "   App URL (Workshop Studio): https://<browser-workspace>/ports/8000/"
log "   App URL (local):           http://localhost:8000/"
log "   Frontend rebuild: run 'rebuild-frontend' alias or restart the service"

# The CloudFormation template owns the Hosted UI callback registration. It
# runs a custom resource after the browser workspace exists, so a stack
# cannot reach CREATE_COMPLETE with an unregistered callback. Keeping that
# dependency in the stack avoids the old detached-oneshot race: the instance
# necessarily booted before the browser endpoint existed, and a failed background
# retry could leave browser sign-in broken while bootstrap still reported ready.
log "✅ OAuth callback registration is a CloudFormation readiness dependency"

# ============================================================================
# STEP 15: STATUS MARKER
# ============================================================================
write_status_json "in_progress" "pending" ""
log "✅ Status marker created"

# Customer identity needs no seeding step here: the database seed writes each
# customer's Cognito username (pellier.customers.cognito_username), which both
# row-level security and the pre-token claim trigger the managed deployment
# installs read.

# ============================================================================
# STEP 15b: OPERATOR IDENTITY BEFORE MANAGED READINESS
#
# The Pellier Operator desk is authorized by membership in one Cognito group, not by
# holding any valid token. Before this existed, `require_operator` stopped at "the token
# verifies and carries a subject", so `marco` could confirm, decline and execute any
# review and call `give_store_credit` directly. The application forbade a shopper-facing agent
# from issuing itself store credit while handing the same shopper the capability through
# the desk.
#
# Seeded here rather than in the CloudFormation template so the group and its member
# travel with the source revision the box checks out, and so a fix does not require an
# asset re-sync. The pool and its four customer principals are created by the template; this
# adds the group and the one account that belongs to it.
#
# NOT best-effort. A failed seeding leaves a console nobody can open, which is the correct
# failure but must be loud: the health gate refuses readiness below.
# ============================================================================
OPERATOR_GROUP="pellier-operators"
# Nadia is the staff member: the one account in the operator group, the one
# who approves Jessica's credit in Lab 4. She signs in with her password.
OPERATOR_USERNAME="${PELLIER_OPERATOR_USERNAME:-nadia}"
OPERATOR_GROUP_OK=false

_pool_id() { echo "${COGNITO_USER_POOL_ID:-${COGNITO_POOL_ID:-}}"; }

if [ -n "$(_pool_id)" ]; then
    log "Seeding the $OPERATOR_GROUP Cognito group and its member..."
    POOL="$(_pool_id)"
    # A public workshop ID must never determine a staff credential.
    # Reuse the password a previous run stored, so a re-run changes nothing in Cognito;
    # the credentials file is rewritten from scratch each run and gets one staff block.
    OPERATOR_PASSWORD="$(aws secretsmanager get-secret-value \
        --secret-id "${COGNITO_TEST_CREDENTIALS_SECRET_ARN:-}" --region "$AWS_REGION" \
        --query SecretString --output text 2>/dev/null \
        | jq -r --arg u "$OPERATOR_USERNAME" \
            '[.users[]? | select((.username | ascii_downcase) == ($u | ascii_downcase)) | .password][0] // empty' \
        2>/dev/null || true)"
    if [ -z "$OPERATOR_PASSWORD" ]; then
        OPERATOR_PASSWORD="$(python3.14 -c 'import secrets; print("Pellier-" + secrets.token_urlsafe(24) + "-1aA")')"
    fi
    OPERATOR_PASSWORD_SET=false

    aws cognito-idp create-group --user-pool-id "$POOL" \
        --group-name "$OPERATOR_GROUP" --region "$AWS_REGION" \
        --description "Authorizes the Pellier Operator desk" >/dev/null 2>&1 || true
    aws cognito-idp admin-create-user --user-pool-id "$POOL" \
        --username "$OPERATOR_USERNAME" --message-action SUPPRESS \
        --region "$AWS_REGION" \
        --user-attributes Name=email,Value="${OPERATOR_USERNAME}@pellier.example.com" \
                          Name=email_verified,Value=true >/dev/null 2>&1 || true
    # The password goes to the CLI through a 0600 file, not argv, which any user can list.
    OPERATOR_CLI_INPUT="$(umask 077; mktemp)"
    if OPERATOR_POOL="$POOL" OPERATOR_NAME="$OPERATOR_USERNAME" OPERATOR_SECRET="$OPERATOR_PASSWORD" \
        jq -n '{UserPoolId: $ENV.OPERATOR_POOL, Username: $ENV.OPERATOR_NAME,
                Password: $ENV.OPERATOR_SECRET, Permanent: true}' >"$OPERATOR_CLI_INPUT" \
        && aws cognito-idp admin-set-user-password \
            --cli-input-json "file://$OPERATOR_CLI_INPUT" \
            --region "$AWS_REGION" >/dev/null 2>&1; then
        OPERATOR_PASSWORD_SET=true
    fi
    rm -f "$OPERATOR_CLI_INPUT"
    aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL" \
        --username "$OPERATOR_USERNAME" --group-name "$OPERATOR_GROUP" \
        --region "$AWS_REGION" >/dev/null 2>&1 || true

    # VERIFY, do not assume. Every call above tolerates "already exists", so success of
    # the calls says nothing; membership is the only fact that matters.
    if [ "$OPERATOR_PASSWORD_SET" = true ] && aws cognito-idp admin-list-groups-for-user --user-pool-id "$POOL" \
         --username "$OPERATOR_USERNAME" --region "$AWS_REGION" \
         --query "Groups[?GroupName=='${OPERATOR_GROUP}'].GroupName" --output text 2>/dev/null \
         | grep -q "$OPERATOR_GROUP"; then
        # boto3 belongs to the participant's Python 3.14 user site. The other values
        # go as literal environment data, never through a shell string; the password
        # goes on stdin, because sudo logs its command line to the journal and any
        # user can list that command line while it runs.
        if ! printf '%s' "$OPERATOR_PASSWORD" | sudo -u "$CODE_EDITOR_USER" env \
            AWS_REGION="$AWS_REGION" \
            COGNITO_TEST_CREDENTIALS_SECRET_ARN="$COGNITO_TEST_CREDENTIALS_SECRET_ARN" \
            OPERATOR_USERNAME="$OPERATOR_USERNAME" \
            python3.14 "$REPO_PATH/scripts/store_operator_credential.py"; then
            fail "Could not persist the staff credential for readiness and Lab 4"
        fi
        OPERATOR_GROUP_OK=true
        log "✅ $OPERATOR_USERNAME is in $OPERATOR_GROUP"
    else
        warn "Could not verify $OPERATOR_USERNAME in $OPERATOR_GROUP — the Operator desk will refuse every caller with 403"
    fi

    # A shopper must NOT be in the group. Asserted rather than assumed, because the whole
    # point is that a valid token is not authorization.
    for SHOPPER in marco anna theo jessica; do
        if aws cognito-idp admin-list-groups-for-user --user-pool-id "$POOL" \
             --username "$SHOPPER" --region "$AWS_REGION" \
             --query "Groups[?GroupName=='${OPERATOR_GROUP}'].GroupName" --output text 2>/dev/null \
             | grep -q "$OPERATOR_GROUP"; then
            fail "$SHOPPER is in $OPERATOR_GROUP — a shopper must never authorize the desk"
            OPERATOR_GROUP_OK=false
        fi
    done
else
    warn "No Cognito pool id — skipped the $OPERATOR_GROUP seeding; the Operator desk will refuse every caller"
fi
export OPERATOR_GROUP_SEEDED="$OPERATOR_GROUP_OK"

# ============================================================================
# STEP 16: WORKSHOP FORMAT — Pre-apply everything participants don't build
# ============================================================================
#
# The required path connects check_stock to the Stock agent and writes the
# not-carried test in pellier.check_stock, then proves the same production path
# through retrieval, memory, Runtime, Gateway, Policy, and the Aurora
# audit ledger. The Stock agent's system prompt and the Router are
# already in place before participants arrive.
#
# This block copies finished reference files from solutions/ into
# their runtime locations under pellier/backend/ and pellier/frontend/.
# Every src path is verified against the actual repo layout — if
# you add new pre-applies, double-check both src and dest exist.
#
# Solutions directory layout:
#   solutions/lab-1-retrieve/   — retrieval reference (observe-only)
#   solutions/lab-2-ground/ — Lab 2's check_stock answer and builders tool module
#   solutions/lab-3-deploy/    — governance reference (observe-only)
#
# Files we explicitly do NOT copy (participants build these):
#   inside lab-2-check-stock.sql     — Lab 2B's not-carried test in pellier.check_stock
#   inside agentcore_gateway.py      — Lab 3A's Support agent - Gateway tools region
#   inside gateway_tool_schemas.py   — Lab 3a's published-tools decision
if [ "${WORKSHOP_FORMAT}" = "builders" ] || [ "${WORKSHOP_FORMAT}" = "governed" ]; then
    log "=========================================="
    log "Workshop: processing ${WORKSHOP_FORMAT} managed path"
    log "=========================================="

    copy_solution() {
        local src="$1" dest="$2" label="$3"
        if [ -f "$REPO_PATH/$src" ]; then
            cp "$REPO_PATH/$src" "$REPO_PATH/$dest" && \
                log "  builders: $label" || warn "  builders: $label copy failed"
        else
            warn "  builders: $label — source missing at $src (skipped)"
        fi
    }

    if [ "${WORKSHOP_FORMAT}" = "builders" ]; then

    # ---- agent_tools.py builders variant ----
    # Byte-identical to the governed module: check_stock's answer lives in the
    # database function pellier.check_stock, so this file holds no task.
    copy_solution "solutions/lab-2-ground/services/agent_tools_builders_preapply.py" \
                  "pellier/backend/services/agent_tools.py" "Agent tools (builders variant)"

    # ---- AgentCore production plumbing ----
    # Memory + Gateway + Policy + Runtime + Identity all import each
    # other and are referenced from pellier/backend/routes/*.py. Without
    # these the FastAPI app won't even start. Note the destination is
    # services/agentcore_runtime.py (NOT backend/agentcore_runtime.py
    # — the routes import services.agentcore_runtime).
    copy_solution "solutions/lab-3-deploy/services/agentcore_runtime.py" \
                  "pellier/backend/services/agentcore_runtime.py" "AgentCore runtime"
    copy_solution "solutions/lab-3-deploy/services/agentcore_memory.py" \
                  "pellier/backend/services/agentcore_memory.py" "AgentCore memory"
    # Policy is managed at the Gateway by the AgentCore CLI project. The old
    # local fake-Cedar service was removed; services/managed_policy.py is the
    # read side used by the operator surface.
    copy_solution "solutions/lab-3-deploy/services/agentcore_identity.py" \
                  "pellier/backend/services/agentcore_identity.py" "AgentCore identity"
    copy_solution "solutions/lab-3-deploy/services/cognito_auth.py" \
                  "pellier/backend/services/cognito_auth.py" "Cognito auth helper"
    copy_solution "solutions/lab-3-deploy/services/otel_trace_extractor.py" \
                  "pellier/backend/services/otel_trace_extractor.py" "OTEL trace extractor"
    else
        log "Governed format: restoring every participant task file to its starter"
        if (
            cd "$REPO_PATH"
            python3.14 scripts/reset_participant_exercises.py --repo "$REPO_PATH"
        ); then
            log "✅ Governed format: every participant task file holds its starter"
        else
            fail "Governed participant task file reset failed"
        fi
    fi

    # ---- AgentCore full managed path ----
    #
    # Keep provisioning failures non-fatal until the backend has launched so
    # facilitators retain logs and a recoverable shell. The final health gate is
    # strict for WORKSHOP_FORMAT=governed and exits bootstrap non-zero unless
    # Memory, Runtime, Gateway, and Policy are all ready. Builders format keeps
    # the managed path optional.
    log "Provisioning full AgentCore managed path (Lambdas + Gateway + Runtime)..."
    export REPO_PATH="$REPO_PATH"
    MANAGED_OUTPUT_JSON="/tmp/pellier-agentcore-managed.json"
    AGENTCORE_OK=true

    # Keep both variable names during the transition; backend config resolves
    # either COGNITO_POOL_ID or COGNITO_USER_POOL_ID.
    export COGNITO_POOL="${COGNITO_POOL:-${COGNITO_POOL_ID:-${COGNITO_USER_POOL_ID:-}}}"
    export COGNITO_CLIENT="${COGNITO_CLIENT:-${COGNITO_CLIENT_ID:-}}"

    # Persist every provisioning INPUT to a recovery file so an operator can
    # re-run scripts/deploy/deploy_all.sh by hand if STEP 16 fails. These come
    # from CFN outputs and are in scope only here in UserData — they are NOT in
    # backend/.env (which holds runtime config, not provisioning inputs) and
    # vanish from an interactive shell. deploy_all.sh auto-sources this file.
    # Written BEFORE provisioning runs so it exists even on a failed deploy.
    PROVISION_ENV="$REPO_PATH/.provision.env"
    cat > "$PROVISION_ENV" << EOF
# Pellier provisioning inputs (CFN outputs) — auto-sourced by scripts/deploy/deploy_all.sh.
# Written by bootstrap-labs.sh STEP 16. Safe to re-source; contains no secrets
# beyond ARNs (the actual DB password lives in Secrets Manager, referenced by ARN).
export AWS_REGION='${AWS_REGION}'
export AWS_DEFAULT_REGION='${AWS_REGION}'
export STACKNAME='${STACKNAME:-${WORKSHOP_STACK_NAME:-}}'
export PGHOSTARN='${DB_CLUSTER_ARN:-}'
export PGSECRET='${DB_SECRET_ARN:-}'
export PGDATABASE='${DB_NAME:-pellier}'
export DB_CLUSTER_ARN='${DB_CLUSTER_ARN:-}'
export DB_SECRET_ARN='${DB_SECRET_ARN:-}'
export STORE_TOOLS_SECRET_ARN='${STORE_TOOLS_SECRET_ARN:-}'
export OPERATOR_TOOLS_SECRET_ARN='${OPERATOR_TOOLS_SECRET_ARN:-}'
export DB_NAME='${DB_NAME:-pellier}'
export COGNITO_POOL='${COGNITO_POOL:-}'
export COGNITO_CLIENT='${COGNITO_CLIENT:-}'
export COGNITO_TEST_CREDENTIALS_SECRET_ARN='${COGNITO_TEST_CREDENTIALS_SECRET_ARN:-}'
export COGNITO_CLIENT_SECRET_ARN='${COGNITO_CLIENT_SECRET_ARN:-}'
export AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN='${AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN:-}'
export AGENTCORE_RUNTIME_LOG_RETENTION_DAYS='${AGENTCORE_RUNTIME_LOG_RETENTION_DAYS:-30}'
export AGENTCORE_ALLOW_SHARED_TRACE_LOG_CHANGES='${AGENTCORE_ALLOW_SHARED_TRACE_LOG_CHANGES:-false}'
export PELLIER_DEPLOYMENT_SUFFIX='${PELLIER_DEPLOYMENT_SUFFIX:-}'
EOF
    chmod 600 "$PROVISION_ENV" 2>/dev/null || true
    chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$PROVISION_ENV" 2>/dev/null || true
    log "Wrote provisioning recovery file: $PROVISION_ENV"

    if ! command -v npx &>/dev/null || ! command -v python3.14 &>/dev/null; then
        warn "Missing npx or python3.14 — skipping managed AgentCore provisioning (backend will still start)"
        write_status_json "failed" "failed" "$MANAGED_OUTPUT_JSON"
        AGENTCORE_OK=false
    fi

    # The workshop and CI use Node 24 LTS. Fail this managed provisioning beat
    # cleanly if the base image fell back to another runtime.
    if [ "$AGENTCORE_OK" = true ]; then
        _ac_node_major="$(node --version 2>/dev/null | sed 's/^v//' | cut -d. -f1)"
        if ! echo "$_ac_node_major" | grep -qE '^[0-9]+$' || [ "$_ac_node_major" -ne 24 ]; then
            warn "Node $(node --version 2>/dev/null || echo 'none') is not the workshop's Node 24 LTS runtime. Skipping managed provisioning; governed readiness cannot pass. Fix: install Node 24 (see bootstrap-environment.sh) and re-run bootstrap-labs.sh."
            write_status_json "failed" "failed" "$MANAGED_OUTPUT_JSON"
            AGENTCORE_OK=false
        fi
    fi

    # Tee the full provisioning run (incl. `agentcore deploy` stdout/stderr) to
    # a dedicated log so a failed run has a single, predictable place to look —
    # /var/log/pellier-agentcore.log — instead of grepping the master bootstrap
    # log. pipefail propagates the python3.14 exit status through the pipe.
    AGENTCORE_LOG="/var/log/pellier-agentcore.log"
    if [ "$AGENTCORE_OK" = true ] && ! sudo -u "$CODE_EDITOR_USER" bash -c "
        export PATH=\"/opt/pellier/bin:/usr/bin:/usr/local/bin:\$HOME/.local/bin:\$PATH\"
        node --version  # log the node the CLI will actually use
        export AWS_REGION='$AWS_REGION'
        export AWS_DEFAULT_REGION='$AWS_REGION'
        export REPO_PATH='$REPO_PATH'
        export DB_CLUSTER_ARN='${DB_CLUSTER_ARN:-}'
        export DB_SECRET_ARN='${DB_SECRET_ARN:-}'
        export STORE_TOOLS_SECRET_ARN='${STORE_TOOLS_SECRET_ARN:-}'
        export OPERATOR_TOOLS_SECRET_ARN='${OPERATOR_TOOLS_SECRET_ARN:-}'
        export DB_NAME='${DB_NAME:-pellier}'
        export COGNITO_POOL='${COGNITO_POOL:-}'
        export COGNITO_CLIENT='${COGNITO_CLIENT:-}'
        export COGNITO_TEST_CREDENTIALS_SECRET_ARN='${COGNITO_TEST_CREDENTIALS_SECRET_ARN:-}'
        export COGNITO_CLIENT_SECRET_ARN='${COGNITO_CLIENT_SECRET_ARN:-}'
        export AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN='${AGENTCORE_RUNTIME_LOG_KMS_KEY_ARN:-}'
        export AGENTCORE_RUNTIME_LOG_RETENTION_DAYS='${AGENTCORE_RUNTIME_LOG_RETENTION_DAYS:-30}'
        export AGENTCORE_ALLOW_SHARED_TRACE_LOG_CHANGES='${AGENTCORE_ALLOW_SHARED_TRACE_LOG_CHANGES:-false}'
        export PELLIER_DEPLOYMENT_SUFFIX='${PELLIER_DEPLOYMENT_SUFFIX:-}'
        # sudo strips the parent environment, so anything the provisioner requires has to
        # be re-exported HERE. AGENT_MODEL_ID was missing and killed the whole managed
        # path: check_model_access.py resolves it at bootstrap time and writes it to
        # pellier/backend/.env, because it is not static (an account without Opus access
        # gets a documented fallback). Passed explicitly so the dependency is visible at
        # the call site; the provisioner also reads that .env as a safety net.
        export AGENT_MODEL_ID='${AGENT_MODEL_ID:-}'
        export WORKSHOP_ID='${WORKSHOP_ID:-dat416}'
        python3.14 '$REPO_PATH/scripts/provision_agentcore_end_to_end.py' \
            --repo-path '$REPO_PATH' \
            --output-json '$MANAGED_OUTPUT_JSON'
    " 2>&1 | tee "$AGENTCORE_LOG"; then
        warn "Managed AgentCore provisioning failed; see $AGENTCORE_LOG and $MANAGED_OUTPUT_JSON (backend will still start)"
        write_status_json "failed" "failed" "$MANAGED_OUTPUT_JSON"
        AGENTCORE_OK=false
    fi

    if [ "$AGENTCORE_OK" = true ]; then
        RUNTIME_ARN="$(jq -r '.runtime.runtime_arn // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        MEMORY_ID="$(jq -r '.memory.memory_id // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        GATEWAY_ID="$(jq -r '.gateway.gateway_id // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        GATEWAY_URL="$(jq -r '.gateway.gateway_url // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        OPERATOR_RUNTIME_ARN="$(jq -r '.operator_runtime.runtime_arn // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        GATEWAY_ARN="$(jq -r '.gateway.gateway_arn // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        POLICY_ENGINE_ID="$(jq -r '.policy.policy_engine_id // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        MANAGED_STATUS="$(jq -r '.status // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        if [ -z "$RUNTIME_ARN" ] || [ -z "$OPERATOR_RUNTIME_ARN" ] || [ -z "$MEMORY_ID" ] \
            || [ -z "$GATEWAY_ID" ] || [ -z "$GATEWAY_URL" ] \
            || [ -z "$GATEWAY_ARN" ] || [ -z "$POLICY_ENGINE_ID" ] \
            || [ "$MANAGED_STATUS" != "ready" ]; then
            warn "Managed provisioning output missing Runtime/Memory/Gateway/Policy readiness (backend will still start)"
            write_status_json "failed" "failed" "$MANAGED_OUTPUT_JSON"
            AGENTCORE_OK=false
        fi
    fi

    if [ "$AGENTCORE_OK" = true ]; then
        upsert_env "AGENTCORE_RUNTIME_ENDPOINT" "$RUNTIME_ARN" "$REPO_PATH/.env"
        upsert_env "AGENTCORE_OPERATOR_RUNTIME_ENDPOINT" "$OPERATOR_RUNTIME_ARN" "$REPO_PATH/.env"
        upsert_env "AGENTCORE_MEMORY_ID" "$MEMORY_ID" "$REPO_PATH/.env"
        upsert_env "AGENTCORE_GATEWAY_ID" "$GATEWAY_ID" "$REPO_PATH/.env"
        upsert_env "AGENTCORE_GATEWAY_ARN" "$GATEWAY_ARN" "$REPO_PATH/.env"
        upsert_env "AGENTCORE_GATEWAY_URL" "$GATEWAY_URL" "$REPO_PATH/.env"
        if [ "${WORKSHOP_FORMAT}" = "governed" ]; then
            # Labs 1 and 2 must run against the participant's local Inventory
            # Agent and hybrid retrieval code. Lab 3 deliberately switches
            # the storefront to this already-provisioned Runtime, after the
            # participant has proved the in-process rail.
            upsert_env "USE_AGENTCORE_RUNTIME" "false" "$REPO_PATH/.env"
        else
            upsert_env "USE_AGENTCORE_RUNTIME" "true" "$REPO_PATH/.env"
        fi
        # Managed AgentCore Policy engine (4th pillar). The provisioner cannot
        # report ready without this id; keep the explicit guard because Lab 4
        # and the Operator's credit execution both read it.
        if [ -n "$POLICY_ENGINE_ID" ]; then
            upsert_env "AGENTCORE_POLICY_ENGINE_ID" "$POLICY_ENGINE_ID" "$REPO_PATH/.env"
            log "✅ Managed AgentCore Policy engine: $POLICY_ENGINE_ID"
        fi
        chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_PATH/.env"
        # /tmp is memory-backed: keep a copy the readers fall back to after a reboot.
        cp -p "$MANAGED_OUTPUT_JSON" "$PELLIER_STATE_DIR/managed-receipt.json" 2>/dev/null \
            || warn "Could not save the managed receipt under $PELLIER_STATE_DIR"
        write_status_json "complete" "ready" "$MANAGED_OUTPUT_JSON"
        log "✅ AgentCore managed path ready"
        # MANAGED_READY builds on APP_READY. A managed proof over an application
        # that never answered /api/health is not a later milestone, so the state
        # stays where it is and the health gate reports the gap.
        if [ "${APP_HEALTH_OK:-false}" = true ]; then
            set_provision_state MANAGED_READY
        else
            warn "Managed path proved but the application never answered /api/health; provision state not advanced"
        fi
    else
        warn "AgentCore managed path NOT ready — continuing so the backend launches. The health gate will flag this; see $AGENTCORE_LOG, then re-run provisioning to recover the Runtime/Gateway path."
        # Preserve CLI-created resources in backend configuration even when a
        # later live proof fails. AGENTCORE_RUNTIME_ENDPOINT stays unset on
        # purpose so the health gate cannot report the Runtime as ready.
        PARTIAL_MEMORY_ID="$(jq -r '.memory.memory_id // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        PARTIAL_GATEWAY_ID="$(jq -r '.gateway.gateway_id // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        PARTIAL_GATEWAY_URL="$(jq -r '.gateway.gateway_url // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        PARTIAL_GATEWAY_ARN="$(jq -r '.gateway.gateway_arn // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        PARTIAL_POLICY_ID="$(jq -r '.policy.policy_engine_id // empty' "$MANAGED_OUTPUT_JSON" 2>/dev/null || true)"
        if [ -n "$PARTIAL_MEMORY_ID" ]; then
            upsert_env "AGENTCORE_MEMORY_ID" "$PARTIAL_MEMORY_ID" "$REPO_PATH/.env"
            log "Salvaged CLI-managed Memory id into .env despite failed proof"
        fi
        if [ -n "$PARTIAL_GATEWAY_ID" ]; then
            upsert_env "AGENTCORE_GATEWAY_ID" "$PARTIAL_GATEWAY_ID" "$REPO_PATH/.env"
        fi
        if [ -n "$PARTIAL_GATEWAY_URL" ]; then
            upsert_env "AGENTCORE_GATEWAY_URL" "$PARTIAL_GATEWAY_URL" "$REPO_PATH/.env"
            log "Salvaged live Gateway endpoint into .env despite failed provisioning"
        fi
        if [ -n "$PARTIAL_GATEWAY_ARN" ]; then
            upsert_env "AGENTCORE_GATEWAY_ARN" "$PARTIAL_GATEWAY_ARN" "$REPO_PATH/.env"
            log "Salvaged live Gateway ARN into .env despite failed provisioning"
        fi
        if [ -n "$PARTIAL_POLICY_ID" ]; then
            upsert_env "AGENTCORE_POLICY_ENGINE_ID" "$PARTIAL_POLICY_ID" "$REPO_PATH/.env"
            log "Salvaged live Policy engine id into .env despite failed provisioning"
        fi
        chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_PATH/.env" 2>/dev/null || true
    fi

    # Recursively re-own the app tree as the participant.
    chown -R "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_PATH/pellier/"

    # The AgentCore project lives at REPO level (.agentcore-project/), OUTSIDE
    # backend_dir — the CodeZip packager copies the whole code-location, so a
    # project rooted inside it copied itself recursively (ENAMETOOLONG,
    # box-verified 2026-06-12). Own it for the participant so the `agentcore`
    # function can read agentcore/.cli/deployed-state.json — the file
    # `agentcore status` needs. If you ever narrow this chown, keep the
    # .agentcore-project subtree participant-owned or the cloud-inspection beat breaks.
    if [ -d "$REPO_PATH/.agentcore-project" ]; then
        chown -R "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$REPO_PATH/.agentcore-project/"
    fi

    # Install the exact AgentCore CLI used by provisioning. Lab 4 deploys one
    # participant policy, so an npx registry fetch cannot sit on the room clock.
    # NOT gated on AGENTCORE_OK: a Runtime-only failure still leaves Gateway +
    # Policy independently usable, and `agentcore status` is exactly the tool
    # for diagnosing the failed beat (box-verified cascade 2026-06-12: gating
    # this on AGENTCORE_OK left the participant with no CLI at all).
    if command -v npm &>/dev/null; then
        log "Installing pinned AgentCore CLI globally (@aws/agentcore@0.29.0)..."
        (umask 022; npm install -g @aws/agentcore@0.29.0 >/dev/null 2>&1) \
            && log "✅ agentcore CLI installed globally ($(command agentcore --version 2>/dev/null || echo 'version check skipped'))" \
            || warn "Global @aws/agentcore@0.29.0 install failed — the agentcore function will fall back to npx; see npm logs."
    fi

    # The pellier.service unit (STEP 14) already runs uvicorn with --reload
    # for builders format and rebuilds the frontend in ExecStartPre. Now
    # that the solution files + AgentCore env are in place, restart the unit
    # once so it picks them up. systemd owns the process — no nohup, no PID
    # file, no second backend fighting for :8000. A restart failure is
    # non-fatal (the health gate reports it); --reload keeps the live-edit DX.
    log "Restarting pellier service to pick up ${WORKSHOP_FORMAT} env..."
    systemctl restart pellier || warn "pellier restart failed — check: journalctl -u pellier"

    sleep 8
    if systemctl is-active --quiet pellier; then
        log "✅ ${WORKSHOP_FORMAT}: pellier service running (systemd)"
    else
        warn "pellier service not active after restart — check: journalctl -u pellier"
    fi

    if [ "$AGENTCORE_OK" = true ]; then
        log "✅ ${WORKSHOP_FORMAT} managed path ready, pellier service restarted"
    else
        warn "${WORKSHOP_FORMAT} managed path incomplete; backend restarted for diagnostics"
    fi
fi

if [ "${WORKSHOP_FORMAT}" != "builders" ] && [ "${WORKSHOP_FORMAT}" != "governed" ]; then
    write_status_json "complete" "not_applicable" ""
fi

# ============================================================================
# STEP 17: WRITE TEST CREDENTIALS FILE
# ============================================================================
# The path is deliberately stable and participant-visible through the
# Workshop Studio stack output. The file itself remains on the participant's
# Code Editor volume; stack outputs must never expose a Cognito password.
CREDENTIALS_FILE="$HOME_FOLDER/test-credentials.txt"
if [ -z "${COGNITO_TEST_CREDENTIALS_SECRET_ARN:-}" ]; then
    fail "COGNITO_TEST_CREDENTIALS_SECRET_ARN is required to create participant sign-in credentials"
fi
if [ ! -x "$REPO_PATH/scripts/write-test-credentials.sh" ]; then
    fail "Missing credential writer: $REPO_PATH/scripts/write-test-credentials.sh"
fi
log "Writing participant test credentials..."
export COGNITO_TEST_CREDENTIALS_SECRET_ARN COGNITO_HOSTED_UI_URL AWS_REGION \
       CODE_EDITOR_USER HOME_FOLDER CREDENTIALS_FILE
if ! OUT_FILE="$CREDENTIALS_FILE" \
    bash "$REPO_PATH/scripts/write-test-credentials.sh" 2>&1 \
    | tee /var/log/pellier-write-credentials.log; then
    fail "Could not write participant sign-in credentials to $CREDENTIALS_FILE"
fi
if [ ! -s "$CREDENTIALS_FILE" ]; then
    fail "Participant credential file is missing or empty: $CREDENTIALS_FILE"
fi

# ============================================================================
# STEP 17b: PRE-BAKE THE GOVERNED BEARER TOKEN HELPER
# ============================================================================
# Labs 3 and 4 run on the authenticated managed rail and
# needs a Cognito access token. In a self-paced room (no facilitator to unblock
# a failed `admin-initiate-auth`), typing that command is the #1 friction +
# failure mode. So we pre-bake a one-command helper that mints a FRESH token
# (tokens expire ~1h, so we generate on demand rather than bake a stale one):
#
#     source ~/pellier-token.sh theo  # sets $PELLIER_TOKEN for AgentCore CLI
#
# The participant never types Cognito plumbing — they get the learning (managed
# Cedar gates at the Gateway), not the auth ceremony. Identity is still REAL:
# the token is a genuine Cognito JWT the Gateway validates.
if [ -n "${COGNITO_TEST_CREDENTIALS_SECRET_ARN:-}" ] && [ -n "${COGNITO_POOL:-${COGNITO_POOL_ID:-}}" ]; then
    log "Writing governed token helper (~/pellier-token.sh)..."
    _TOKEN_POOL="${COGNITO_POOL:-${COGNITO_POOL_ID}}"
    _TOKEN_CLIENT="${COGNITO_CLIENT:-${COGNITO_CLIENT_ID:-}}"
    # The participant's ~ is /home/$CODE_EDITOR_USER, NOT $HOME_FOLDER
    # (/workshop) — writing only to $HOME_FOLDER made `source
    # ~/pellier-token.sh` a No-such-file (box-verified 2026-06-12). Write to
    # the real home; symlink at $HOME_FOLDER for any content that used it.
    _TOKEN_HELPER="/home/$CODE_EDITOR_USER/pellier-token.sh"
    cat > "$_TOKEN_HELPER" <<TOKENEOF
#!/usr/bin/env bash
# Mint a fresh Cognito access token for the governed Runtime and Policy proof.
# Usage:  source ~/pellier-token.sh          # default persona (Marco)
#         source ~/pellier-token.sh anna     # mint Anna's token instead
#         source ~/pellier-token.sh theo     # mint Theo's
#         source ~/pellier-token.sh jessica  # mint Jessica's Lab 4 token
# The Cognito users are named after the workshop anchors, so the access token carries
# the chosen name (the access token's \`username\` claim, lowercased — NOT
# cognito:username, that's the ID token; box-verified 2026-06-12) through the
# JWT-gated Gateway – identity passthrough you can see. Case-insensitive match;
# no argument selects Marco, while an unknown named principal fails closed.
# Sets \$PELLIER_TOKEN.
_want="\${1:-}"
_creds=\$(aws secretsmanager get-secret-value \\
  --secret-id "$COGNITO_TEST_CREDENTIALS_SECRET_ARN" --region "$AWS_REGION" \\
  --query SecretString --output text 2>/dev/null)
_pair=\$(echo "\$_creds" | python3.14 -c 'import sys,json;w=(sys.argv[1] if len(sys.argv)>1 else "").strip().lower();us=[x for x in json.load(sys.stdin).get("users",[]) if str(x.get("username","")).strip()];matches=[x for x in us if x["username"].strip().lower()==w];chosen=(us[0] if not w and us else matches[0] if len(matches)==1 else None);print((chosen["username"]+"\\t"+chosen["password"]) if chosen else "")' "\$_want" 2>/dev/null)
if [ -z "\$_pair" ]; then
  echo "✗ Unknown Cognito username '\$_want'. Expected marco, anna, theo, or jessica."
  unset PELLIER_TOKEN
  return 1 2>/dev/null || exit 1
fi
IFS=\$'\\t' read -r _u _p <<< "\$_pair"
# The app client is configured WITH a secret, so admin-initiate-auth must
# send SECRET_HASH = b64(hmac-sha256(client_secret, username+client_id)) or
# Cognito rejects with NotAuthorizedException (box-verified 2026-06-12).
_ap="USERNAME=\$_u,PASSWORD=\$_p"
_csarn='${COGNITO_CLIENT_SECRET_ARN:-}'
if [ -n "\$_csarn" ]; then
  _csec=\$(aws secretsmanager get-secret-value --secret-id "\$_csarn" --region "$AWS_REGION" --query SecretString --output text 2>/dev/null)
  _csec=\$(echo "\$_csec" | python3.14 -c 'import sys,json;s=sys.stdin.read().strip();print(json.loads(s).get("client_secret",s) if s.startswith("{") else s)' 2>/dev/null)
  _sh=\$(python3.14 -c 'import sys,hmac,hashlib,base64;u,c,k=sys.argv[1:4];print(base64.b64encode(hmac.new(k.encode(),(u+c).encode(),hashlib.sha256).digest()).decode())' "\$_u" "$_TOKEN_CLIENT" "\$_csec" 2>/dev/null)
  [ -n "\$_sh" ] && _ap="\$_ap,SECRET_HASH=\$_sh"
fi
export PELLIER_TOKEN=\$(aws cognito-idp admin-initiate-auth \\
  --user-pool-id "$_TOKEN_POOL" --client-id "$_TOKEN_CLIENT" \\
  --auth-flow ADMIN_USER_PASSWORD_AUTH \\
  --auth-parameters "\$_ap" \\
  --query 'AuthenticationResult.AccessToken' --output text 2>/dev/null)
if [ -n "\$PELLIER_TOKEN" ] && [ "\$PELLIER_TOKEN" != "None" ]; then
  echo "✅ \\\$PELLIER_TOKEN minted for \$_u (use: -H \"Authorization: Bearer \\\$PELLIER_TOKEN\")"
else
  echo "✗ Token mint failed – check Cognito provisioning (/var/log/pellier-agentcore.log)"
fi
TOKENEOF
    chown "$CODE_EDITOR_USER:$CODE_EDITOR_USER" "$_TOKEN_HELPER" 2>/dev/null || true
    ln -sf "$_TOKEN_HELPER" "$HOME_FOLDER/pellier-token.sh" 2>/dev/null || true
    log "✅ Governed token helper ready: source ~/pellier-token.sh"
fi

# ============================================================================
# STEP 18b: RESTORE THE GOVERNED PARTICIPANT STARTING STATE
#
# Reset runs the full health gate. Its Operator account, group membership,
# and saved credential must exist first, including on a brand-new pool.
# Seed sample preferences afterwards so reset does not remove them.
# ============================================================================
if [ "${WORKSHOP_FORMAT}" = "governed" ] && [ "${AGENTCORE_OK:-false}" = true ]; then
    log "Restoring canonical governed state after live Runtime and Policy proof..."
    # The reset ends with the health gate, which requires E2E_PROVED in the
    # governed format. That state is written after STEP 19, so this run is
    # marked as bootstrap's own proving phase.
    if sudo -u "$CODE_EDITOR_USER" bash -c "
        export PELLIER_REPO='$REPO_PATH'
        export PELLIER_PROVISION_PHASE=bootstrap
        bash '$REPO_PATH/scripts/reset-governed-workshop.sh'
    " 2>&1 | tee /var/log/pellier-governed-reset.log; then
        log "✅ Governed database, evidence, and Policy state reset"
    else
        fail "Governed reset failed; see /var/log/pellier-governed-reset.log"
    fi
fi

# ============================================================================
# STEP 18c: SEED SAMPLE PREFERENCES (users 1-3)
# ============================================================================
if [ -n "${COGNITO_USER_POOL_ID:-}" ] && [ -x "$REPO_PATH/scripts/seed-sample-preferences.sh" ]; then
    log "Seeding sample preferences for test users 1-3..."
    export COGNITO_USER_POOL_ID COGNITO_CLIENT_ID COGNITO_CLIENT_SECRET_ARN \
           COGNITO_TEST_CREDENTIALS_SECRET_ARN AWS_REGION
    export BACKEND_URL="${BACKEND_URL:-http://localhost:8000}"
    bash "$REPO_PATH/scripts/seed-sample-preferences.sh" 2>&1 | tee /var/log/pellier-seed-preferences.log || \
        warn "seed-sample-preferences.sh reported issues"
fi

# ============================================================================
# STEP 18d: CONFIRM THE APPENDIX'S MEMORY DEEP DIVE IN THE BACKGROUND
#
# Provisioning proved the user preferences a turn and Lab 3 read. Theo's facts,
# summary and episode can form long after that, so they are confirmed without
# holding the box; event_readiness.py reports the result to the facilitator.
# This worker's unit kills its whole control group on exit, so the check runs as
# its own transient unit.
# ============================================================================
if [ "${WORKSHOP_FORMAT}" = "governed" ] && [ "${AGENTCORE_OK:-false}" = true ] && [ -n "${MEMORY_ID:-}" ]; then
    if command -v systemd-run >/dev/null 2>&1; then
        log "Confirming the Memory deep dive in the background ($PELLIER_STATE_DIR/memory-deep-dive.json)"
        systemd-run --unit=pellier-memory-deep-dive --collect --uid="$CODE_EDITOR_USER" \
            --property=StandardOutput=append:/var/log/pellier-memory-deep-dive.log \
            --property=StandardError=append:/var/log/pellier-memory-deep-dive.log \
            "$(command -v python3.14)" "$REPO_PATH/scripts/deploy/check_memory_deep_dive.py" \
            --memory-id "$MEMORY_ID" --region "$AWS_REGION" \
            --status-file "$PELLIER_STATE_DIR/memory-deep-dive.json" >/dev/null || \
            warn "Could not start the Memory deep-dive check; run scripts/deploy/check_memory_deep_dive.py by hand"
    else
        warn "systemd-run not found; the Memory deep-dive check did not start"
    fi
fi

# ============================================================================
# STEP 18e: BEDROCK MODEL ACCESS AGAIN, BEFORE THE HEALTH GATE
#
# STEP 8b ran minutes after the account was created, when its Bedrock access can still be
# switching on (check_model_access.py names a 15-minute wait); that run lets Sonnet 5.5 stand
# in for a denied Opus 5.5. The workshop runs on Opus 5.5, so the preflight runs again here,
# after the database and AgentCore setup (about 17 minutes later on the 24 November event).
# recheck_model_access.sh verifies the running backend before skipping a box already on Opus.
# It reloads saved settings after an unsuccessful restart. A model still silent here
# reads as not ready in the record, with the same command as its fix.
# ============================================================================
log "Checking Bedrock model access again before the health gate..."
recheck_status=0
# As the participant, like STEP 8b (that user's python3.14 has boto3); the restart uses the
# participant's passwordless `systemctl restart pellier` from STEP 14's sudoers entry.
sudo -u "$CODE_EDITOR_USER" env PELLIER_REPO="$REPO_PATH" AWS_REGION="${AWS_REGION:-us-east-1}" \
    HEALTH_TRIES=60 bash "$REPO_PATH/scripts/recheck_model_access.sh" 2>&1 \
    | tee -a /var/log/model-access-preflight.log || recheck_status=$?
case "$recheck_status" in
    0) log "✅ Bedrock model access: the Catalog and Support agents use Claude Opus 5.5" ;;
    3) warn "Claude Opus 5.5 still does not answer; the readiness record will say so" ;;
    *) warn "Second model-access preflight failed; see /var/log/model-access-preflight.log" ;;
esac

# ============================================================================
# SUMMARY
# ============================================================================
log "=========================================="
log "Stage 2: Running final workshop readiness checks"
log "=========================================="
echo ""
echo "✅ Pellier Backend (FastAPI + Strands) installed"
echo "✅ Pellier Frontend (React) dependencies installed"
echo "✅ Database setup complete (expanded product corpus + warehouse inventory)"
echo "✅ MCP server config written to pellier/config/mcp-server-config.json"
echo "✅ Bash environment configured (psql ready)"
if [ "${WORKSHOP_FORMAT}" = "builders" ]; then
    echo "✅ pellier systemd service enabled — python3.14 -m uvicorn --reload on :8000 (live .py edits)"
else
    echo "✅ pellier systemd service enabled (single process on :8000)"
fi
echo ""
echo "🌐 App is live at: https://<browser-workspace>/ports/8000/"
echo "   Frontend + API both served by one uvicorn process (systemd)."
echo "   Edits to pellier/backend/*.py reload automatically (builders)."
echo "   Edits to pellier/frontend/src/ require: rebuild-frontend"
echo ""
echo "Quick Commands:"
echo "  psql                             # Connect to database"
echo "  journalctl -fu pellier           # Backend service log (both formats)"
echo "  cat /var/log/pellier-agentcore.log # AgentCore deploy log (Gateway + Runtime)"
echo "  rebuild-frontend                 # Rebuild SPA + restart app"
echo "  health                           # One-shot readiness check (catalog/memory/runtime)"
echo ""

# ============================================================================
# STEP 19: POST-BOOT HEALTH GATE
# ============================================================================
# One consolidated PASS/FAIL summary so the facilitator sees readiness at a
# glance. Give the backend a moment to come up first. A failed gate is fatal for
# the governed workshop and warning-only for the one-hour builders format.
# FALSE until a gate actually runs and passes. Initialised true, a health-gate.sh
# that is missing or not executable skipped the `if` below and left the flag true:
# governed bootstrap then wrote E2E_PROVED and CloudFormation reported a proved
# environment with no gate evidence behind it. Absence of evidence is not a pass.
HEALTH_GATE_OK=false
if [ -x "$REPO_PATH/scripts/health-gate.sh" ]; then
    log "Running post-boot health gate..."
    sleep 5
    # This is the proving run: E2E_PROVED is written only after it passes, so the
    # gate's own E2E_PROVED requirement is relaxed for it (a FAILED state is not).
    # `set -o pipefail` is on, so the gate's status survives the pipe into tee.
    if sudo -u "$CODE_EDITOR_USER" bash -c "
        export PELLIER_REPO='$REPO_PATH'
        export WORKSHOP_FORMAT='${WORKSHOP_FORMAT}'
        export PELLIER_PROVISION_PHASE=bootstrap
        bash '$REPO_PATH/scripts/health-gate.sh'
    " 2>&1 | tee /var/log/pellier-health-gate.log; then
        HEALTH_GATE_OK=true
    else
        warn "Health gate reported NOT READY — see /var/log/pellier-health-gate.log"
    fi
else
    warn "No health gate to run at $REPO_PATH/scripts/health-gate.sh; readiness is unproven"
fi

# ============================================================================
# STEP 20: EVENT READINESS RECORD (for the facilitator; participants never see it)
# ============================================================================
# The same read-only checks as workshop-start.sh, Theo's AgentCore Memory included,
# capped so they cannot hold provisioning, recorded with a UTC time in the
# participant's ~/.pellier/readiness.json and in CloudWatch Logs
# (/aws/pellier/readiness, one stream per instance). scripts/event_readiness.py reads
# it back before the event. It runs before the governed failure below so a box that
# is not ready still leaves a record, and a not-ready record is never a bootstrap
# failure of its own: the health gate above decides that.
log "Recording event readiness..."
if sudo -u "$CODE_EDITOR_USER" -H env PELLIER_REPO="$REPO_PATH" AWS_REGION="$AWS_REGION" \
    PATH="/opt/pellier/bin:$PATH" \
    timeout 300 python3.14 "$REPO_PATH/scripts/event_readiness.py" --record \
    2>&1 | tee /var/log/pellier-readiness.log; then
    log "✅ Event readiness recorded: READY FOR LAB 1"
else
    warn "Event readiness recorded as NOT READY; see /var/log/pellier-readiness.log"
fi

log "=========================================="

if [ "$HEALTH_GATE_OK" != true ] && [ "${WORKSHOP_FORMAT}" = "governed" ]; then
    fail "Governed workshop readiness failed; CloudFormation must not report this environment ready"
fi

# The gate that just passed covers the seeded Operator token mint, an
# authenticated call through the application, the managed invocation receipt
# and the evidence receipt. A literal browser session is not run on the box.
if [ "$HEALTH_GATE_OK" = true ] && [ "${WORKSHOP_FORMAT}" = "governed" ]; then
    set_provision_state E2E_PROVED
fi

exit 0
