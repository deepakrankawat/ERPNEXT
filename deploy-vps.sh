#!/usr/bin/env bash

set -Eeuo pipefail

COMPOSE_FILE="docker-compose.prod.yml"
WEB_SERVICE="frappe-web"
CANONICAL_SITE_NAME="engine.lexocrates.com"

fail() {
	echo "ERROR: $*" >&2
	exit 1
}

command -v git >/dev/null 2>&1 || fail "Git is not installed."
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || \
	fail "This script must be run from a Git checkout."
cd "$REPO_ROOT"

echo "=========================================================="
echo " Lexocrates LPO & ERPNext production deployment"
echo "=========================================================="

CURRENT_BRANCH="$(git branch --show-current)"
[ -n "$CURRENT_BRANCH" ] || fail "The Git checkout is in detached HEAD state."
echo "[0/6] Pulling the latest $CURRENT_BRANCH changes..."
git pull --ff-only origin "$CURRENT_BRANCH"

command -v docker >/dev/null 2>&1 || fail "Docker is not installed."
docker compose version >/dev/null 2>&1 || fail "Docker Compose plugin is not installed."

[ -f .env ] || fail "Create .env from .env.example, replace every CHANGE_ME value, then rerun."

set -a
# shellcheck disable=SC1091
source .env
set +a

for variable in SITE_NAME DB_ROOT_PASSWORD ADMIN_PASSWORD; do
	value="${!variable:-}"
	[ -n "$value" ] || fail "$variable is required in .env."
	case "$value" in
		CHANGE_ME*|Secret*|admin|development.localhost|*.example.com)
			fail "$variable still contains a development/default value."
			;;
	esac
done

[ "$SITE_NAME" = "$CANONICAL_SITE_NAME" ] || \
	fail "SITE_NAME must be $CANONICAL_SITE_NAME for this production deployment."

for variable in DB_ROOT_PASSWORD ADMIN_PASSWORD; do
	value="${!variable}"
	[ "${#value}" -ge 16 ] || fail "$variable must contain at least 16 characters."
done

[ "${DEVELOPER_MODE:-0}" = "0" ] || fail "DEVELOPER_MODE must be 0 for production."
mkdir -p sites logs

echo "[1/6] Validating and building the production stack..."
docker compose -f "$COMPOSE_FILE" config --quiet
if [ "${LEX_REQUIRE_ENCRYPTED_STORAGE:-0}" = "1" ]; then
	python3 ops/security_backup.py || fail "Current database, file, log or Redis storage is unverified."
fi
# Build the shared application image once. `docker compose build` previously
# built the same 4GB+ Dockerfile independently for every Frappe service and
# could stall a production VPS while exporting several copies concurrently.
docker build -t lex-prod:latest -f Dockerfile.prod .
docker compose -f "$COMPOSE_FILE" up -d mariadb redis-cache redis-queue clamav-updater

echo "[2/6] Waiting for MariaDB readiness..."
for attempt in $(seq 1 60); do
	if docker compose -f "$COMPOSE_FILE" exec -T mariadb \
		mysqladmin ping -h localhost -u root -p"$DB_ROOT_PASSWORD" --silent >/dev/null 2>&1; then
		break
	fi
	[ "$attempt" -lt 60 ] || fail "MariaDB did not become ready within 5 minutes."
	sleep 5
done

echo "[3/6] Starting application services..."
docker compose -f "$COMPOSE_FILE" up -d "$WEB_SERVICE" socketio scheduler worker-short worker-long

bench_exec() {
	docker compose -f "$COMPOSE_FILE" exec -T "$WEB_SERVICE" "$@"
}

echo "[4/6] Preparing common Frappe configuration and site..."
bench_exec python -c 'from pathlib import Path; p = Path("sites/common_site_config.json"); p.exists() or p.write_text("{}\n")'
bench_exec bench set-config -g db_host mariadb
bench_exec bench set-config -g redis_cache redis://redis-cache:6379
bench_exec bench set-config -g redis_queue redis://redis-queue:6379
bench_exec bench set-config -g redis_socketio redis://redis-queue:6379
# 9000 is used by the development Compose stack on many VPSs.  The host
# binding is configurable, while Frappe still listens on internal port 9000.
bench_exec bench set-config -g socketio_port 9000
bench_exec bench set-config -g webserver_port 8000
bench_exec bench set-config -g default_site "$SITE_NAME"

if ! bench_exec test -f "sites/$SITE_NAME/site_config.json"; then
	bench_exec bench new-site "$SITE_NAME" \
		--admin-password "$ADMIN_PASSWORD" \
		--db-root-password "$DB_ROOT_PASSWORD" \
		--mariadb-user-host-login-scope="%"
	bench_exec bench --site "$SITE_NAME" execute frappe.db.set_single_value \
		--args '["System Settings", {"language": "en", "time_zone": "UTC"}]'
fi

# `bench build` already ran once inside the isolated Docker build stage,
# which has no network route to redis-cache, so it couldn't update the
# assets_json manifest it writes there - pages keep referencing whichever
# hash that manifest last agreed on, silently drifting from the dist/ files
# actually on disk. Rerun it now that the container has full compose network
# access, so the manifest and the files it points at always match.
echo "[4b/6] Rebuilding frontend assets with full network access..."
bench_exec bench build

# Nginx serves /assets/<app>/ straight off this repo's apps/<app>/<app>/public/
# on the host (see /etc/nginx/sites-enabled/*), but dist/ only ever gets
# written inside the container's own filesystem - apps/ isn't a mounted
# volume, so the host copy never updates on its own. Copy it out after every
# build so Nginx never serves a stale or missing bundle.
echo "[4c/6] Syncing built frontend assets to the host for Nginx..."
WEB_CID="$(docker compose -f "$COMPOSE_FILE" ps -q "$WEB_SERVICE")"
for app in frappe erpnext; do
	rm -rf "apps/$app/$app/public/dist"
	docker cp "$WEB_CID:/home/frappe/frappe-bench/apps/$app/$app/public/dist" "apps/$app/$app/public/dist"
done

echo "[5/6] Installing apps and applying migrations..."
for app in erpnext lex erpnext_custom; do
	if ! bench_exec bench --site "$SITE_NAME" list-apps --format text | grep -qx "$app"; then
		bench_exec bench --site "$SITE_NAME" install-app "$app"
	fi
done
bench_exec bench --site "$SITE_NAME" set-config developer_mode 0
bench_exec bench --site "$SITE_NAME" set-config allow_tests 0
bench_exec bench --site "$SITE_NAME" set-config host_name "https://$SITE_NAME"
bench_exec bench --site "$SITE_NAME" set-config restart_supervisor_on_update 1
bench_exec bench --site "$SITE_NAME" set-config disable_website_cache 1
bench_exec bench --site "$SITE_NAME" migrate
bench_exec bench --site "$SITE_NAME" enable-scheduler
bench_exec bench --site "$SITE_NAME" clear-cache

echo "[6/6] Restarting and checking web/realtime service health..."
docker compose -f "$COMPOSE_FILE" restart "$WEB_SERVICE" socketio scheduler worker-short worker-long
if [ "${LEX_REQUIRE_ENCRYPTED_STORAGE:-0}" = "1" ]; then
	python3 ops/security_backup.py || fail "Recheck the deployed storage mounts."
fi

for attempt in $(seq 1 30); do
	if docker compose -f "$COMPOSE_FILE" exec -T socketio \
		curl --fail --silent \
		-H "Host: $SITE_NAME" \
		-H "X-Frappe-Site-Name: $SITE_NAME" \
		http://127.0.0.1:8000/api/method/ping | grep -q '"pong"'; then
		break
	fi
	[ "$attempt" -lt 30 ] || fail "Socket.IO cannot reach Frappe web authentication on 127.0.0.1:8000."
	sleep 2
done

SOCKETIO_HOST_PORT="${SOCKETIO_PORT:-9001}"
for attempt in $(seq 1 15); do
	SOCKETIO_HANDSHAKE="$(curl --fail --silent --show-error \
		-H "Origin: https://$SITE_NAME" \
		"http://127.0.0.1:${SOCKETIO_HOST_PORT}/socket.io/?EIO=4&transport=polling")" || true
	[[ "$SOCKETIO_HANDSHAKE" == 0* ]] && break
	[ "$attempt" -lt 15 ] || \
		fail "Socket.IO polling handshake failed on port ${SOCKETIO_HOST_PORT}. Check that the host port is free and Nginx points to the same port."
	sleep 2
done

docker compose -f "$COMPOSE_FILE" ps

echo "=========================================================="
echo " Deployment completed for https://$SITE_NAME"
echo " Configure host Nginx/Certbot before exposing the service."
echo "=========================================================="
