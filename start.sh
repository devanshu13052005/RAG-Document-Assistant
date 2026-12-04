#!/usr/bin/env bash
# RoadDoc RAG: one command to run the whole application on any machine with Docker.
#
#   ./start.sh            build and start everything, wait until ready, print the link
#   ./start.sh status     show services and indexing progress
#   ./start.sh logs       follow backend + worker logs
#   ./start.sh stop       stop (data is kept)
#   ./start.sh reset      stop and DELETE all data (asks first)
#
# Needs: Docker with Compose v2.24+ (Docker Desktop on macOS/Windows; on Windows run this
# from WSL or Git Bash). Everything else (Postgres, Redis, the embedding model) runs in
# containers. First start downloads ~2.2 GB for the embedding model.
#
# Optional environment: FRONTEND_PORT / BACKEND_PORT to choose ports, and LLM keys
# (DEEPSEEK_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY) are read from .env if you add them.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
ENV_FILE=".env"
BOOTSTRAP_TIMEOUT_S=${BOOTSTRAP_TIMEOUT_S:-2400}   # first run downloads the model
READY_TIMEOUT_S=${READY_TIMEOUT_S:-600}

if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; else B= G= Y= R= N=; fi
info() { printf '%s==>%s %s\n' "$B" "$N" "$*"; }
warn() { printf '%sWARNING:%s %s\n' "$Y" "$N" "$*" >&2; }
die()  { printf '%sERROR:%s %s\n' "$R" "$N" "$*" >&2; exit 1; }

dc() { docker compose "$@"; }

# --- checks -----------------------------------------------------------------------------

check_docker() {
  command -v docker >/dev/null 2>&1 || die "Docker is not installed. Install Docker Desktop (macOS/Windows) or Docker Engine (Linux): https://docs.docker.com/get-docker/"
  docker info >/dev/null 2>&1 || die "Docker is installed but not running (or you lack permission). Start Docker Desktop, or on Linux: sudo systemctl start docker, and add yourself to the docker group."
  local v
  v=$(docker compose version --short 2>/dev/null) || die "Docker Compose v2 is missing (the 'docker compose' command)."
  v=${v#v}
  local major=${v%%.*} rest=${v#*.}; local minor=${rest%%.*}
  if [ "$major" -lt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -lt 24 ]; }; then
    die "Docker Compose $v is too old; 2.24 or newer is needed."
  fi
  local mem
  mem=$(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0)
  if [ "${mem:-0}" -gt 0 ] && [ "$mem" -lt $((6 * 1024 * 1024 * 1024)) ]; then
    warn "Docker has $((mem / 1024 / 1024 / 1024)) GB of memory. The embedding model needs about 6 GB in total; raise the limit in Docker Desktop > Settings > Resources if services crash."
  fi
  command -v curl >/dev/null 2>&1 || die "curl is needed to check that the app is up."
}

# --- secrets ----------------------------------------------------------------------------

random_hex() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex "$1"
  else head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; fi
}

env_value() {  # value of KEY in .env (last one wins), without surrounding spaces/quotes
  [ -f "$ENV_FILE" ] || return 0
  { grep -E "^[[:space:]]*$1=" "$ENV_FILE" || true; } | tail -n1 \
    | sed -E "s/^[[:space:]]*$1=//; s/^[\"']//; s/[\"'][[:space:]]*$//; s/[[:space:]]+$//"
}

GENERATED_PASSWORD=""

ensure_env() {
  [ -f "$ENV_FILE" ] || { : > "$ENV_FILE"; chmod 600 "$ENV_FILE"; info "Created $ENV_FILE"; }
  local added=()
  for key in POSTGRES_PASSWORD APP_DB_PASSWORD; do
    if [ -z "$(env_value "$key")" ]; then
      printf '\n%s=%s\n' "$key" "$(random_hex 16)" >> "$ENV_FILE"; added+=("$key")
    fi
  done
  local jwt; jwt=$(env_value JWT_SECRET)
  if [ "${#jwt}" -lt 32 ]; then
    [ -n "$jwt" ] && sed -i.bak -E '/^[[:space:]]*JWT_SECRET=/d' "$ENV_FILE" && rm -f "$ENV_FILE.bak"
    printf '\nJWT_SECRET=%s\n' "$(random_hex 32)" >> "$ENV_FILE"; added+=(JWT_SECRET)
  fi
  if [ -z "$(env_value SEED_DEV_PASSWORD)" ]; then
    GENERATED_PASSWORD="demo-$(random_hex 6)"
    printf '\nSEED_DEV_PASSWORD=%s\n' "$GENERATED_PASSWORD" >> "$ENV_FILE"; added+=(SEED_DEV_PASSWORD)
  fi
  [ ${#added[@]} -gt 0 ] && info "Generated in $ENV_FILE: ${added[*]}"
  if [ -n "$GENERATED_PASSWORD" ] && dc ps -a --format '{{.Service}}' 2>/dev/null | grep -qx postgres; then
    warn "An existing database was found; the new SEED_DEV_PASSWORD only applies to users created from now on."
  fi
  return 0
}

# --- ports ------------------------------------------------------------------------------

port_in_use() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

running_port() {  # host port already published by this project's service, if running
  dc port "$1" "$2" 2>/dev/null | sed -E 's/.*:([0-9]+)$/\1/' | head -n1
}

pick_port() {  # $1 service, $2 container port, $3 preferred
  local p; p=$(running_port "$1" "$2")
  if [ -n "$p" ]; then echo "$p"; return; fi
  p=$3
  while port_in_use "$p"; do p=$((p + 1)); done
  echo "$p"
}

# --- waiting ----------------------------------------------------------------------------

wait_bootstrap() {
  info "Setting up (migrations, embedding model download on first run, seed data)..."
  local start=$SECONDS last=""
  while :; do
    local state code
    state=$(dc ps -a --format '{{.State}}' bootstrap 2>/dev/null | head -n1)
    if [ "$state" = "exited" ]; then
      code=$(dc ps -a --format '{{.ExitCode}}' bootstrap | head -n1)
      [ "$code" = "0" ] && { echo; return 0; }
      echo; dc logs --tail 40 bootstrap >&2 || true
      die "Setup failed (bootstrap exit code $code). The log is above."
    fi
    local line
    line=$(dc logs --tail 1 --no-log-prefix bootstrap 2>/dev/null | tr '\r' '\n' | grep -v '^\s*$' | tail -n1 | cut -c1-90 || true)
    if [ -n "$line" ] && [ "$line" != "$last" ]; then printf '\r\e[K    %s' "$line"; last=$line; fi
    [ $((SECONDS - start)) -gt "$BOOTSTRAP_TIMEOUT_S" ] && { echo; die "Setup took longer than ${BOOTSTRAP_TIMEOUT_S}s. Check: ./start.sh logs"; }
    sleep 3
  done
}

wait_http() {  # $1 url, $2 label
  local start=$SECONDS
  until curl -fsS -o /dev/null "$1" 2>/dev/null; do
    [ $((SECONDS - start)) -gt "$READY_TIMEOUT_S" ] && { dc logs --tail 30 backend frontend >&2 || true; die "$2 did not come up at $1"; }
    sleep 2
  done
}

indexing_counts() {
  dc exec -T postgres psql -U roaddoc_owner -d roaddoc -tAc \
    "SELECT count(*) FILTER (WHERE status = 'ready') || '/' || count(*) || '/' || count(*) FILTER (WHERE status = 'failed') FROM document_versions" \
    2>/dev/null | tr -d '[:space:]'
}

wait_indexing() {
  local start=$SECONDS counts ready total failed
  while :; do
    counts=$(indexing_counts || true)
    IFS=/ read -r ready total failed <<<"${counts:-0/0/0}"
    printf '\r\e[K    Indexed documents: %s of %s' "${ready:-0}" "${total:-0}"
    if [ "${total:-0}" -gt 0 ] && [ $(( ${ready:-0} + ${failed:-0} )) -ge "$total" ]; then
      echo
      [ "${failed:-0}" -gt 0 ] && warn "$failed document(s) failed to index; see Manage Documents in the app."
      return 0
    fi
    if [ $((SECONDS - start)) -gt "$READY_TIMEOUT_S" ]; then
      echo; warn "Indexing is still running; the app is usable and will show progress."; return 0
    fi
    sleep 3
  done
}

lan_ip() {
  local ip=""
  if command -v ip >/dev/null 2>&1; then
    ip=$(ip route get 1.1.1.1 2>/dev/null | sed -nE 's/.* src ([0-9.]+).*/\1/p' | head -n1)
  fi
  if [ -z "$ip" ] && command -v ipconfig >/dev/null 2>&1; then
    ip=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)
  fi
  if [ -z "$ip" ] && command -v hostname >/dev/null 2>&1; then
    ip=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
  fi
  echo "$ip"
}

# --- commands ---------------------------------------------------------------------------

cmd_start() {
  check_docker
  ensure_env
  FRONTEND_PORT=$(pick_port frontend 5173 "${FRONTEND_PORT:-5173}")
  BACKEND_PORT=$(pick_port backend 8000 "${BACKEND_PORT:-8000}")
  export FRONTEND_PORT BACKEND_PORT
  [ "$FRONTEND_PORT" != 5173 ] && info "Port 5173 is busy; using $FRONTEND_PORT for the app."
  [ "$BACKEND_PORT" != 8000 ] && info "Port 8000 is busy; using $BACKEND_PORT for the API."

  info "Building and starting containers (first build takes a few minutes)..."
  dc up -d --build --remove-orphans
  wait_bootstrap
  info "Waiting for the API and web app..."
  wait_http "http://localhost:${BACKEND_PORT}/api/health" "The API"
  wait_http "http://localhost:${FRONTEND_PORT}/api/health" "The web app"
  wait_indexing

  local ip url_lan="" password
  ip=$(lan_ip)
  [ -n "$ip" ] && url_lan="http://${ip}:${FRONTEND_PORT}"
  password=${GENERATED_PASSWORD:-"(SEED_DEV_PASSWORD in $(pwd)/$ENV_FILE)"}

  cat <<EOF

${G}${B}RoadDoc RAG is running.${N}

  Open:            ${B}http://localhost:${FRONTEND_PORT}${N}
EOF
  [ -n "$url_lan" ] && echo "  On your network: ${url_lan}   (other devices; allow the port in your firewall)"
  cat <<EOF
  API docs:        http://localhost:${BACKEND_PORT}/docs

  Sign in as:      admin | headoffice | eng_pkg1 | eng_pkg2 | eng_pkg12
  Password:        ${password}

  Stop: ./start.sh stop     Logs: ./start.sh logs     Status: ./start.sh status
EOF
  if [ -z "$(env_value DEEPSEEK_API_KEY)$(env_value GEMINI_API_KEY)$(env_value OPENAI_API_KEY)" ]; then
    echo "  Answers use the offline extractive mode. To use an LLM, add e.g. DEEPSEEK_API_KEY=... to $ENV_FILE and run ./start.sh again."
  fi
}

cmd_status() {
  check_docker
  dc ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}\t{{.Ports}}'
  local c; c=$(indexing_counts || true)
  [ -n "$c" ] && echo "Documents ready/total/failed: $c"
  local p; p=$(running_port frontend 5173)
  [ -n "$p" ] && echo "App: http://localhost:$p"
  return 0
}

cmd_reset() {
  check_docker
  printf '%sThis deletes the database, uploaded PDFs and the downloaded model.%s Type "delete" to continue: ' "$R" "$N"
  read -r answer
  [ "$answer" = "delete" ] || { echo "Cancelled."; exit 1; }
  dc down -v --remove-orphans
  info "All data removed. Run ./start.sh to start fresh."
}

case "${1:-start}" in
  start)  cmd_start ;;
  status) cmd_status ;;
  logs)   check_docker; dc logs -f --tail 100 backend worker ;;
  stop)   check_docker; dc down; info "Stopped. Data is kept; ./start.sh starts it again." ;;
  reset)  cmd_reset ;;
  -h|--help|help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//' ;;
  *) die "Unknown command '$1'. Use: start | status | logs | stop | reset" ;;
esac
