#!/bin/sh
# One-command local full-stack harness for the Freebuff preview.
#
# Boots a real MongoDB and the FastAPI API, bootstraps a preview administrator,
# then runs the CRA dev server, which proxies same-origin /api -> the API. The
# browser therefore gets a data-backed NexusMSP that can be clicked through and
# tested after a workspace has been idle, archived or freshly restored.
#
# Run from the repository root:  ./scripts/dev-stack.sh  (or: sh ./scripts/dev-stack.sh)
#
# The harness provisions what the preview host drops between sessions:
#   - the backend virtualenv and its pinned requirements
#   - the frontend install from pnpm-lock.yaml (using corepack when pnpm is not
#     on PATH, which is the normal state on a restored Freebuff workspace)
#   - the preview administrator, its credentials and a token-free session
#     handoff (the panel opens the bare /auth/callback path and exchanges it
#     with the local API, because the preview proxy can drop a query string)
#
# MongoDB is always on 127.0.0.1:27017, the API on 127.0.0.1:8000, and the CRA
# dev server on 0.0.0.0:3001 (the port the Freebuff preview host forwards).
# NEXUS_PREVIEW_PORT may override 3001 for a different preview host; an ambient
# PORT is deliberately ignored so a stale shell value cannot move the preview.
#
# This is a TEST-ONLY harness. Runtime secrets are generated once and kept
# owner-only in .local/preview-secrets, never as real values, so a restart keeps
# existing browser sessions valid. Its data, credentials and logs live under
# the gitignored .local/ directory and are never committed.
#
# A host whose login shell cannot parse /etc/profile may print
# "sh: 29: source: not found" before this harness says anything: that is image
# noise from bash-only `source` under dash, not this script.
set -e

ROOT="$(pwd)"
PY="$ROOT/.venv/bin/python"
UVICORN="$ROOT/.venv/bin/uvicorn"
PYTHON_BIN="${NEXUS_PREVIEW_PYTHON:-python3}"
MONGO_BIN="$ROOT/.local/mongo/bin/mongod"
MONGO_DATA="${NEXUS_PREVIEW_MONGO_DATA:-$ROOT/.local/mongo-data-preview}"
PROVISION_LOG="$ROOT/.local/provision.log"
PORT="${NEXUS_PREVIEW_PORT:-3001}"
PREVIEW_EMAIL="${NEXUS_PREVIEW_EMAIL:-avery@nexus.preview}"
CREDS_FILE="$ROOT/.local/preview-credentials"
# Retired: earlier harness versions wrote the session JWT to this file. It is
# removed on start so no credential survives in the workspace, and nothing
# recreates it.
STALE_TOKEN_FILE="$ROOT/.local/preview-session.token"
SIGNIN_FILE="$ROOT/.local/preview-signin.path"

mkdir -p "$ROOT/.local" "$ROOT/.preview" "$MONGO_DATA" "$ROOT/backend/uploads/preview"

# ---------------------------------------------------------------------------
# Runtime provisioning
# ---------------------------------------------------------------------------

# pnpm is not on PATH on a restored sandbox even though corepack is, so resolve
# a runner that works: an existing pnpm, otherwise the version pinned by the
# frontend packageManager field.
PNPM_BIN="$(command -v pnpm 2>/dev/null || true)"
PNPM_PIN=""
if [ -z "$PNPM_BIN" ] && command -v corepack >/dev/null 2>&1; then
  PNPM_PIN="$(node -p "require('./frontend/package.json').packageManager" 2>/dev/null || true)"
  case "$PNPM_PIN" in
    pnpm@*) ;;
    *) PNPM_PIN="pnpm" ;;
  esac
fi

run_pnpm() {
  if [ -n "$PNPM_BIN" ]; then
    "$PNPM_BIN" "$@"
  else
    corepack "$PNPM_PIN" "$@"
  fi
}

provision_backend() {
  [ -x "$UVICORN" ] && return 0
  echo "[dev-stack] provisioning backend virtualenv (first run downloads pinned requirements)..."
  if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "[dev-stack] cannot provision: $PYTHON_BIN is not available. Install Python 3.12+ and rerun." >&2
    exit 1
  fi
  if ! "$PYTHON_BIN" -m venv "$ROOT/.venv" >>"$PROVISION_LOG" 2>&1; then
    echo "[dev-stack] could not create $ROOT/.venv; tail of $PROVISION_LOG:" >&2
    tail -n 30 "$PROVISION_LOG" >&2 || true
    exit 1
  fi
  if ! "$ROOT/.venv/bin/pip" install --no-input -r "$ROOT/backend/requirements.txt" >>"$PROVISION_LOG" 2>&1; then
    echo "[dev-stack] backend dependency install failed; tail of $PROVISION_LOG:" >&2
    tail -n 30 "$PROVISION_LOG" >&2 || true
    exit 1
  fi
  echo "[dev-stack] backend virtualenv ready"
}

provision_frontend() {
  [ -x "$ROOT/frontend/node_modules/.bin/craco" ] && return 0
  if [ -z "$PNPM_BIN" ] && ! command -v corepack >/dev/null 2>&1; then
    echo "[dev-stack] cannot provision frontend: neither pnpm nor corepack is available." >&2
    echo "[dev-stack] install Node 20+ (which ships corepack) or install pnpm, then rerun." >&2
    exit 1
  fi
  echo "[dev-stack] installing frontend dependencies from pnpm-lock.yaml..."
  if ! ( cd "$ROOT/frontend" && run_pnpm install --frozen-lockfile ) >>"$PROVISION_LOG" 2>&1; then
    echo "[dev-stack] frontend dependency install failed; tail of $PROVISION_LOG:" >&2
    tail -n 30 "$PROVISION_LOG" >&2 || true
    exit 1
  fi
  echo "[dev-stack] frontend dependencies ready"
}

provision_backend
provision_frontend

if [ ! -x "$MONGO_BIN" ]; then
  echo "[dev-stack] cannot start: missing $MONGO_BIN (the MongoDB server binary is gitignored)." >&2
  echo "[dev-stack] re-provision .local/mongo on this host, then rerun." >&2
  exit 1
fi

wait_port() {
  i=0
  while ! "$PY" -c "import socket,sys; socket.create_connection((sys.argv[1],int(sys.argv[2])),2).close()" "$1" "$2" 2>/dev/null; do
    i=$((i+1)); [ "$i" -ge 90 ] && { echo "[dev-stack] $3 not listening on $1:$2" >&2; return 1; }
    sleep 1
  done
}

wait_http() {
  i=0
  while ! "$PY" -c "import sys,urllib.request; urllib.request.urlopen(sys.argv[1],timeout=3).read()" "$1" 2>/dev/null; do
    # A cold CRA compile can take over a minute before the first HTML response.
    i=$((i+1)); [ "$i" -ge 180 ] && { echo "[dev-stack] $2 not healthy at $1" >&2; return 1; }
    sleep 1
  done
}

port_busy() {
  "$PY" - "$1" <<'PY'
import socket, sys
sock = socket.socket()
sock.settimeout(1)
try:
    sock.connect(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
finally:
    sock.close()
sys.exit(0)
PY
}

# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

# Stop only the processes this harness recorded. A name-based pkill can match
# the agent shell that started the harness, so the PID files are the contract.
MONGOD_PID=""
API_PID=""
CRA_PID=""

# pnpm -> craco -> webpack-dev-server is a tree. Walk children by parent PID
# (never by command name) so a stopped harness never leaves port 3001 held.
kill_tree() {
  signal="$1"
  parent="$2"
  for child in $(pgrep -P "$parent" 2>/dev/null || true); do
    kill_tree "$signal" "$child"
  done
  kill "-$signal" "$parent" 2>/dev/null || true
}

stop_tree() {
  pid="$1"
  [ -n "$pid" ] || return 0
  kill -0 "$pid" 2>/dev/null || return 0
  kill_tree TERM "$pid"
  i=0
  while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 20 ]; do i=$((i+1)); sleep 0.5; done
  kill -0 "$pid" 2>/dev/null && kill_tree KILL "$pid"
  return 0
}

cleanup() {
  stop_tree "$CRA_PID"
  stop_tree "$API_PID"
  stop_tree "$MONGOD_PID"
  rm -f "$ROOT/.local/dev-stack.cra.pid" "$ROOT/.local/dev-stack.api.pid" "$ROOT/.local/dev-stack.mongod.pid"
  return 0
}
trap cleanup EXIT INT TERM

stop_recorded() {
  name="$1"
  file="$ROOT/.local/dev-stack.$name.pid"
  [ -f "$file" ] || return 0
  pid="$(cat "$file" 2>/dev/null || true)"
  stop_tree "$pid"
  rm -f "$file"
}

stop_recorded cra
stop_recorded mongod
stop_recorded api

for port in 27017 8000 "$PORT"; do
  if port_busy "$port"; then
    echo "[dev-stack] port $port is already in use by another process." >&2
    echo "[dev-stack] stop that process (or the previous preview stack) and rerun." >&2
    exit 1
  fi
done

# Test-only runtime configuration. The signing and encryption secrets are
# created once and kept owner-only under the gitignored .local/ directory, so a
# restart preserves the pane's session and any locally encrypted test settings.
# They are never real values and are never committed. The database is real but
# starts empty: no demo tenants, devices or tickets are seeded.
SECRETS_FILE="$ROOT/.local/preview-secrets"
if [ ! -f "$SECRETS_FILE" ]; then
  ( umask 077
    printf 'JWT_SECRET=%s\n' "$("$PY" -c 'import secrets; print(secrets.token_urlsafe(48))')" > "$SECRETS_FILE"
    printf 'NEXUS_SECRET_ENCRYPTION_KEY=%s\n' "$("$PY" -c 'import secrets; print(secrets.token_hex(32))')" >> "$SECRETS_FILE" )
  chmod 600 "$SECRETS_FILE"
fi
JWT_SECRET="$(sed -n 's/^JWT_SECRET=//p' "$SECRETS_FILE")"
NEXUS_SECRET_ENCRYPTION_KEY="$(sed -n 's/^NEXUS_SECRET_ENCRYPTION_KEY=//p' "$SECRETS_FILE")"
if [ -z "$JWT_SECRET" ] || [ -z "$NEXUS_SECRET_ENCRYPTION_KEY" ]; then
  echo "[dev-stack] $SECRETS_FILE is missing a key; remove it and rerun to regenerate." >&2
  exit 1
fi
export MONGO_URL="mongodb://127.0.0.1:27017"
export DB_NAME="nexusops_preview"
export JWT_SECRET
export NEXUS_SECRET_ENCRYPTION_KEY
export NEXUS_RUN_BACKGROUND_WORKERS="false"
export NEXUS_UPLOADS_DIR="$ROOT/backend/uploads/preview"
# Test-only preview sign-in. The API serves POST /api/auth/preview-session only
# while this flag is set in a non-production runtime and the call arrives from
# the loopback proxy, so a real deployment answers 404 exactly like an absent
# route. The handoff path itself carries no token.
export NEXUS_PREVIEW_BOOTSTRAP="1"
export NEXUS_PREVIEW_EMAIL="$PREVIEW_EMAIL"

echo "[dev-stack] starting mongod on 127.0.0.1:27017 (dbpath $MONGO_DATA)..."
"$MONGO_BIN" --dbpath "$MONGO_DATA" --bind_ip 127.0.0.1 --port 27017 \
  --logpath "$ROOT/.local/mongod.log" --logappend >/dev/null 2>&1 &
MONGOD_PID=$!
echo "$MONGOD_PID" > "$ROOT/.local/dev-stack.mongod.pid"
if ! wait_port 127.0.0.1 27017 "mongod"; then
  echo "[dev-stack] tail of $ROOT/.local/mongod.log:" >&2
  tail -n 20 "$ROOT/.local/mongod.log" >&2 2>/dev/null || true
  echo "[dev-stack] if that reports a stale lock or an unclean shutdown, remove $MONGO_DATA/mongod.lock once no mongod is running." >&2
  exit 1
fi
echo "[dev-stack] mongod ready"

echo "[dev-stack] starting FastAPI on 127.0.0.1:8000..."
"$UVICORN" server:app --host 127.0.0.1 --port 8000 --app-dir "$ROOT/backend" \
  > "$ROOT/.local/uvicorn.log" 2>&1 &
API_PID=$!
echo "$API_PID" > "$ROOT/.local/dev-stack.api.pid"
if ! wait_http "http://127.0.0.1:8000/api/health" "FastAPI"; then
  echo "[dev-stack] tail of $ROOT/.local/uvicorn.log:" >&2
  tail -n 20 "$ROOT/.local/uvicorn.log" >&2 2>/dev/null || true
  exit 1
fi
echo "[dev-stack] FastAPI healthy"

# Bootstrap the preview administrator the first time, then reuse the stored
# credential on every restart. The account is a real Nexus user in the preview
# database, not a mock: the dashboard stays in its First Light state until a
# technician creates real clients, devices or tickets.
# The session token is only verified in memory: the handoff file names a path,
# and the browser exchanges that path for its own session, so the JWT never
# lands in a file at all.
rm -f "$STALE_TOKEN_FILE"
echo "[dev-stack] preparing the preview account..."
if ! "$PY" - "$ROOT" "$PREVIEW_EMAIL" "$CREDS_FILE" "$SIGNIN_FILE" <<'PY'
import json
import os
import secrets
import string
import sys
import urllib.error
import urllib.request

root, email, creds_path, signin_path = sys.argv[1:5]
api = "http://127.0.0.1:8000"


def call(path, payload=None, token=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(api + path, data=data, headers={"Content-Type": "application/json"})
    if token:
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())


def write_private(path, text):
    # Credentials stay owner-only and inside gitignored .local/.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def read_credentials():
    if not os.path.exists(creds_path):
        return {}
    values = {}
    with open(creds_path) as handle:
        for line in handle:
            if "=" in line:
                key, value = line.rstrip("\n").split("=", 1)
                values[key] = value
    return values


stored = read_credentials()
email = stored.get("email", email)
password = stored.get("password")
token = None

if password:
    try:
        token = call("/api/auth/login", {"email": email, "password": password}).get("token")
    except urllib.error.HTTPError as error:
        # A stale credential is recoverable only while the preview database has
        # no users; otherwise the harness must say so instead of faking a login.
        if error.code not in (401, 403, 429):
            raise

if not token:
    alphabet = string.ascii_letters + string.digits
    password = "Nx" + "".join(secrets.choice(alphabet) for _ in range(20)) + "!7aA"
    try:
        token = call("/api/auth/register", {"name": "Avery Chen", "email": email, "password": password}).get("token")
    except urllib.error.HTTPError as error:
        if error.code in (400, 403):
            print(f"[dev-stack] cannot sign in {email}: the preview database already has users but", file=sys.stderr)
            print("[dev-stack] .local/preview-credentials is missing or stale.", file=sys.stderr)
            print(f"[dev-stack] remove {root}/.local/mongo-data-preview and rerun to recreate a fresh preview database.", file=sys.stderr)
            sys.exit(1)
        raise
    write_private(creds_path, f"email={email}\npassword={password}\n")

if not token:
    print("[dev-stack] the authentication service did not return a session token.", file=sys.stderr)
    sys.exit(1)

user = call("/api/auth/me", token=token)
# The handoff is the bare callback path: the preview proxy can drop a query
# string, and AuthCallbackPage exchanges the path for its session server-side.
# A path is not a secret, so this file is written plainly beside the protected
# credentials file.
with open(signin_path, "w") as handle:
    handle.write("/auth/callback")
print(f"[dev-stack] preview account ready: {user.get('email')} ({user.get('role')})")
PY
then
  exit 1
fi

echo "[dev-stack] starting CRA dev server on 0.0.0.0:$PORT..."
cd "$ROOT/frontend"
export HOST=0.0.0.0
export BROWSER=none
export REACT_APP_BACKEND_URL=
export NEXUS_PROXY_TARGET="http://127.0.0.1:8000"
export PORT
# State readiness explicitly once the preview port answers, so the first slow
# webpack compile is never read as a failed start.
( wait_http "http://127.0.0.1:$PORT/" "CRA dev server" \
    && echo "[dev-stack] preview ready on 0.0.0.0:$PORT (open the Browser panel on this port)" \
    && echo "[dev-stack] signed-in handoff: $SIGNIN_FILE (open its path once to reach the dashboard)" ) &
# CRA runs as a tracked background child and the script waits on it. A shell
# waiting on a foreground child defers its TERM trap until that child exits, so
# a foreground `pnpm start` made the harness impossible to stop cleanly.
run_pnpm start &
CRA_PID=$!
echo "$CRA_PID" > "$ROOT/.local/dev-stack.cra.pid"
wait "$CRA_PID"
