#!/usr/bin/env bash
# Manage DataPilot logins (per person) for the Traefik route.
#   sudo bash deploy/traefik/users.sh add <username>              # add a person / change their password (hidden prompt)
#   sudo bash deploy/traefik/users.sh add <username> --generate   # same, with a random password shown once on screen
#   sudo bash deploy/traefik/users.sh remove <username>           # remove a person's access
#   sudo bash deploy/traefik/users.sh list                        # list usernames
# Passwords are stored only as bcrypt hashes (users.htpasswd). With no users, the public route is stopped.
# Domain and port come from deploy/traefik/route.env (DATAPILOT_DOMAIN, APP_PORT).
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
USERS_FILE="$DIR/users.htpasswd"
ENV_FILE="$DIR/.env"            # generated: DATAPILOT_USERS (+ domain/port), consumed by docker compose
ROUTE_ENV="$DIR/route.env"      # you edit: DATAPILOT_DOMAIN=..., APP_PORT=...
COMPOSE=(docker compose -f "$DIR/docker-compose.route.yml" --project-directory "$DIR")

[ "$(id -u)" -eq 0 ] || { echo "Run as root (sudo)."; exit 1; }
[ -f "$ROUTE_ENV" ] || { echo "Create $ROUTE_ENV with DATAPILOT_DOMAIN=your.domain and APP_PORT=8502"; exit 1; }
umask 077
[ -f "$USERS_FILE" ] || touch "$USERS_FILE"

apply() {
  local users
  users="$(paste -sd, "$USERS_FILE")"
  if [ -z "$users" ]; then
    { cat "$ROUTE_ENV"; echo "DATAPILOT_USERS=none"; } > "$ENV_FILE"
    "${COMPOSE[@]}" down
    rm -f "$ENV_FILE"
    if docker ps --format '{{.Names}}' | grep -qx datapilot-route; then
      echo "ERROR: route container still running. Stop it with: docker rm -f datapilot-route"; exit 1
    fi
    echo "No users left: public access is OFF (the app is still reachable through an SSH tunnel)."
    return
  fi
  # Single quotes: Docker Compose keeps the value literal, so the $ signs in bcrypt hashes survive.
  { cat "$ROUTE_ENV"; printf "DATAPILOT_USERS='%s'\n" "$users"; } > "$ENV_FILE"
  "${COMPOSE[@]}" up -d --force-recreate
  domain="$(grep -E '^DATAPILOT_DOMAIN=' "$ROUTE_ENV" | cut -d= -f2)"
  echo "Public access is ON: https://${domain} ($(wc -l < "$USERS_FILE") user(s))."
}

valid_name() { [[ "$1" =~ ^[a-zA-Z0-9._-]{2,32}$ ]] || { echo "Username must be 2-32 letters, digits, . _ or -"; exit 1; }; }

bcrypt_hash() {
  # Password is passed on stdin (never on a command line). libxcrypt bcrypt ($2b$), accepted by Traefik.
  python3 -W ignore -c 'import crypt, sys; print(crypt.crypt(sys.stdin.read(), crypt.mksalt(crypt.METHOD_BLOWFISH)))'
}

case "${1:-}" in
  add)
    NAME="${2:-}"; valid_name "$NAME"
    if [ "${3:-}" = "--generate" ]; then
      P1="$(python3 -c "import secrets; a='abcdefghjkmnpqrstuvwxyz23456789'; print('-'.join(''.join(secrets.choice(a) for _ in range(4)) for _ in range(4)))")"
      P2="$P1"; SHOW_PW=1
    else
      read -rsp "New password for '$NAME' (min 10 characters, hidden): " P1; echo
      read -rsp "Type it again: " P2; echo
    fi
    [ "$P1" = "$P2" ] || { echo "Passwords don't match. Nothing changed."; exit 1; }
    [ "${#P1}" -ge 10 ] || { echo "Password too short (min 10). Nothing changed."; exit 1; }
    HASH="$(printf '%s' "$P1" | bcrypt_hash)"
    case "$HASH" in \$2[aby]\$*) ;; *) echo "bcrypt hashing failed. Nothing changed."; exit 1;; esac
    grep -v "^${NAME}:" "$USERS_FILE" > "$USERS_FILE.tmp" || true
    echo "${NAME}:${HASH}" >> "$USERS_FILE.tmp"
    mv "$USERS_FILE.tmp" "$USERS_FILE"
    if [ "${SHOW_PW:-0}" = 1 ]; then
      echo "============================================================"
      echo "  Username: $NAME"
      echo "  Password: $P1"
      echo "  Write this down now - it will not be shown again."
      echo "============================================================"
    fi
    apply
    ;;
  remove)
    NAME="${2:-}"; valid_name "$NAME"
    grep -v "^${NAME}:" "$USERS_FILE" > "$USERS_FILE.tmp" || true
    mv "$USERS_FILE.tmp" "$USERS_FILE"
    echo "Removed '$NAME' (if it existed)."
    apply
    ;;
  list)
    cut -d: -f1 "$USERS_FILE"
    ;;
  *)
    sed -n '2,8p' "$0"; exit 1
    ;;
esac
