#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
APP_DIR="${APP_DIR:-/opt/soulcuts}"
PROJECT_NAME="${COMPOSE_PROJECT_NAME:-soulcuts}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CURRENT_LINK="${APP_DIR}/current"
RECOVERY_MARKER="${APP_DIR}/backend-recovery-required"
COMPOSE_FILE="${ROOT_DIR}/docker-compose.prod.yml"
ENV_FILE="${ROOT_DIR}/versions/production.env"
WRITERS_STOPPING=false
PAUSED_VERIFIED=false
CUTOVER="${ROOT_DIR}/scripts/master-mono-dispatch-cutover.py"
compose() {
  docker compose --project-name "${PROJECT_NAME}" --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" "$@"
}
preflight_sentry_store() {
  local runtime_uid
  runtime_uid="$(docker run --rm --pull=never --network none --entrypoint python "${next_backend}" -c 'import os; print(os.geteuid())')"
  python3 "${ROOT_DIR}/scripts/check-sentry-incident-store.py" "${runtime_uid}"
  docker run --rm --interactive --pull=never --network none --read-only \
    --cap-drop ALL --security-opt no-new-privileges --pids-limit 32 --memory 64m --cpus 0.5 \
    --mount type=bind,src=/opt/soulcuts/data/sentry-incidents,dst=/state,readonly \
    --entrypoint python "${next_backend}" - --runtime-store \
    < "${ROOT_DIR}/scripts/check-sentry-incident-store.py"
}
source "${ROOT_DIR}/scripts/release-lock.sh"
acquire_release_lock
[[ -L "${CURRENT_LINK}" ]] || { echo 'An existing current release is required; bootstrap is a separate procedure.' >&2; exit 1; }
PREVIOUS_RELEASE="$(readlink -f "${CURRENT_LINK}")"
lease_pid=""
lease_log=""
cleanup() {
  if [[ -n "${lease_pid}" ]]; then
    kill -TERM "${lease_pid}" 2>/dev/null || true
    wait "${lease_pid}" 2>/dev/null || true
  fi
  if [[ -n "${lease_log}" ]]; then rm -f "${lease_log}"; fi
  rm -f "${RELEASE_LOCK}/pid"
  rmdir "${RELEASE_LOCK}"
}
trap cleanup EXIT
start_cutover_lease() {
  local line="" attempt
  lease_log="$(mktemp "${APP_DIR}/.release-lease-XXXXXXXX")"
  python3 -I -B "${ROOT_DIR}/scripts/hold-release-lease.py" "${ROOT_DIR}" > "${lease_log}" 2>&1 &
  lease_pid=$!
  for ((attempt=0; attempt<65; attempt++)); do
    IFS= read -r line < "${lease_log}" || true
    if [[ "$line" =~ ^CUTOVER_LEASE_PID=([1-9][0-9]*)[[:space:]]CUTOVER_LEASE_START_US=([1-9][0-9]{14,17})$ ]]; then
      export CUTOVER_LEASE_PID="${BASH_REMATCH[1]}" CUTOVER_LEASE_START_US="${BASH_REMATCH[2]}"
      return
    fi
    if [[ "$line" =~ ^LEASE_FAILURE=([A-Za-z0-9_]+)$ ]]; then
      echo "Paired database lease failure code: ${BASH_REMATCH[1]}" >&2
      break
    fi
    kill -0 "${lease_pid}" 2>/dev/null || break
    sleep 1
  done
  echo 'Could not acquire the paired database lease; no writers stopped.' >&2
  return 1
}
previous_backend="$(python3 "${ROOT_DIR}/scripts/release-backend-pin.py" "${PREVIOUS_RELEASE}/versions/production.env")"
next_backend="$(python3 "${ROOT_DIR}/scripts/release-backend-pin.py" "${ENV_FILE}")"
BACKEND_CHANGED=false
[[ "${previous_backend}" == "${next_backend}" ]] || BACKEND_CHANGED=true
# Release pins, not inherited shell overrides, define backend-change ownership.
export BACKEND_IMAGE="${next_backend}"
# Keep the Shop search setting tied to this release's Compose environment file.
unset NUXT_PUBLIC_SEARCH_INDEXING_ENABLED
REQUIRED_SCOPE=""
admin_only_image=""
shop_only_image=""
public_only_image=""
if [[ -f "${ROOT_DIR}/versions/deploy.scope" ]]; then
  REQUIRED_SCOPE="$(cat "${ROOT_DIR}/versions/deploy.scope")"
fi
if [[ "${REQUIRED_SCOPE}" == blue-green ]]; then
  unset PUBLIC_SITE_IMAGE BLOG_IMAGE ADMIN_APP_IMAGE SHOP_IMAGE CADDY_IMAGE POSTGRES_IMAGE
elif [[ "${REQUIRED_SCOPE}" == edge-runtime || "${REQUIRED_SCOPE}" == caddy-only ]]; then
  unset PUBLIC_SITE_IMAGE BLOG_IMAGE ADMIN_APP_IMAGE SHOP_IMAGE CADDY_IMAGE POSTGRES_IMAGE
  cmp -s "${PREVIOUS_RELEASE}/versions/production.env" "${ENV_FILE}" || {
    echo 'Runtime-only release requires unchanged image pins and application settings.' >&2
    exit 1
  }
elif [[ -f "${ROOT_DIR}/versions/deploy.scope" ]]; then
  case "${REQUIRED_SCOPE}" in
    admin-app)
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --allow-unchanged)" ;;
    backend-only)
      [[ "${BACKEND_CHANGED}" == true ]] || exit 1
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --backend-only)" ;;
    backend-admin)
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --backend-admin)" ;;
    backend-admin-shop)
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --backend-admin-shop --allow-unchanged)"
      shop_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --backend-admin-shop --allow-unchanged --shop-image)"
      [[ -n "${shop_only_image}" ]] || { echo 'Required backend/admin/Shop scope refused.' >&2; exit 1; }
      export SHOP_IMAGE="${shop_only_image}" ;;
    backend-shop)
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --backend-shop)"
      shop_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --backend-shop --shop-image)"
      [[ -n "${shop_only_image}" ]] || { echo 'Required backend/Shop scope refused.' >&2; exit 1; }
      export SHOP_IMAGE="${shop_only_image}" ;;
    public-site|public-admin)
      if [[ "${REQUIRED_SCOPE}" == public-site ]]; then
        cmp -s <(sed '/^PUBLIC_SITE_IMAGE=/d' "${PREVIOUS_RELEASE}/versions/production.env") \
               <(sed '/^PUBLIC_SITE_IMAGE=/d' "${ROOT_DIR}/versions/production.env") || {
          echo 'Unexpected non-public configuration change.' >&2
          exit 1
        }
      fi
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --public-admin --allow-unchanged)"
      public_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --public-admin --allow-unchanged --public-image)"
      [[ -n "${public_only_image}" ]] || { echo 'Required public/admin scope refused.' >&2; exit 1; }
      export PUBLIC_SITE_IMAGE="${public_only_image}" ;;
    admin-shop)
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --admin-shop --allow-unchanged)"
      shop_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --admin-shop --allow-unchanged --shop-image)"
      [[ -n "${shop_only_image}" ]] || { echo 'Required Shop scope refused.' >&2; exit 1; }
      export SHOP_IMAGE="${shop_only_image}" ;;
    shop-seo)
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --shop-seo)"
      shop_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --shop-seo --shop-image)"
      public_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --shop-seo --public-image)"
      caddy_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --shop-seo --caddy-image)"
      [[ -n "${shop_only_image}" && -n "${public_only_image}" && -n "${caddy_only_image}" ]] || { echo 'Required Shop SEO scope refused.' >&2; exit 1; }
      export SHOP_IMAGE="${shop_only_image}" PUBLIC_SITE_IMAGE="${public_only_image}" CADDY_IMAGE="${caddy_only_image}" ;;
    shop-ingress)
      admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --shop-ingress --allow-unchanged)"
      shop_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --shop-ingress --allow-unchanged --shop-image)"
      caddy_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}" --shop-ingress --allow-unchanged --caddy-image)"
      [[ -n "${shop_only_image}" && -n "${caddy_only_image}" ]] || { echo 'Required Shop ingress scope refused.' >&2; exit 1; }
      export SHOP_IMAGE="${shop_only_image}" CADDY_IMAGE="${caddy_only_image}" ;;
    *) echo 'Unsupported required deployment scope.' >&2; exit 1 ;;
  esac
  [[ -n "${admin_only_image}" ]] || { echo 'Required scope refused: other pins or shared configuration differ or are unavailable.' >&2; exit 1; }
  export ADMIN_APP_IMAGE="${admin_only_image}"
fi
failed() {
  local status="${1:-$?}"
  trap - ERR
  trap '' INT TERM HUP
  if [[ "${WRITERS_STOPPING}" == true ]]; then
    echo 'Deployment failed. Refusing automatic image rollback; database writers remain stopped.' >&2
    if [[ "${PAUSED_VERIFIED}" == true ]]; then
      python3 "${CUTOVER}" refence --release "${ROOT_DIR}" || true
    fi
    compose stop --timeout 90 backend booking-sms-reminders || true
    echo "Recovery marker retained: ${RECOVERY_MARKER}" >&2
  fi
  exit "${status}"
}
trap failed ERR
trap 'failed 130' INT TERM HUP
if [[ -e "${RECOVERY_MARKER}" ]]; then
  echo 'Backend recovery is required; reconcile schema, queues and release before clearing the marker.' >&2
  exit 1
fi
for file in "${COMPOSE_FILE}" "${ENV_FILE}"; do
  [[ -f "${file}" ]] || { echo "Missing required file: ${file}" >&2; exit 1; }
done
for name in caddy postgres backend public-site blog admin-app shop; do
  [[ -f "${APP_DIR}/env/${name}.env" ]] || { echo "Missing ${name} environment file" >&2; exit 1; }
done
[[ -d "${APP_DIR}/data/uploads" ]] || { echo 'Missing persistent uploads directory' >&2; exit 1; }
cd "${ROOT_DIR}"
compose config -q
python3 "${ROOT_DIR}/scripts/verify-deployed-images.py" --pins-only
python3 "${ROOT_DIR}/scripts/check-ingress-network.py" "${PROJECT_NAME}_api_ingress"
export APP_DIR COMPOSE_PROJECT_NAME="${PROJECT_NAME}"
if [[ "${REQUIRED_SCOPE}" == caddy-only ]]; then
  if ! cmp -s "${PREVIOUS_RELEASE}/docker-compose.prod.yml" "${COMPOSE_FILE}"; then
    python3 "${ROOT_DIR}/scripts/validate-caddy-media-mount.py" \
      "${PREVIOUS_RELEASE}/docker-compose.prod.yml" "${COMPOSE_FILE}"
    # The compatible backend must publish master images before Caddy switches.
    compose exec -T backend python -m app.services.published_barber_media
  fi
  compose exec -T caddy caddy validate --config - --adapter caddyfile < caddy/Caddyfile
  if ! compose up -d --no-deps --pull never --wait --wait-timeout 90 caddy ||
     ! bash scripts/verify-release-runtime.sh "${ROOT_DIR}"; then
    docker compose --project-name "${PROJECT_NAME}" --env-file "${PREVIOUS_RELEASE}/versions/production.env" \
      -f "${PREVIOUS_RELEASE}/docker-compose.prod.yml" up -d --no-deps --pull never --wait --wait-timeout 90 caddy
    exit 1
  fi
  ln -sfn "${ROOT_DIR}" "${CURRENT_LINK}"
  exit 0
fi
if [[ "${REQUIRED_SCOPE}" == blue-green ]]; then
  python3 -B scripts/blue-green.py "${PREVIOUS_RELEASE}"
  exit 0
fi
if [[ "${REQUIRED_SCOPE}" == edge-runtime ]]; then
  mkdir -p "${APP_DIR}/routing"
  # Validate the loopback exporter before switching workers.
  compose config --format json | python3 -c '
import json, sys
env = json.load(sys.stdin)["services"]["backend"]["environment"]
port = env.get("API_METRICS_PORT")
if port and port != "9299":
    sys.exit("API_METRICS_PORT must match the installed loopback probe on 9299")
'
  compose exec -T backend python -m app.core.migration_readiness
  # Install the compatible BE image before changing the scheduler role.
  compose exec -T backend test -f /app/app/scheduler.py
  compose exec -T backend test -f /app/app/metrics_runtime.py
  python3 -B scripts/blue-green.py "${PREVIOUS_RELEASE}"
  exit 0
elif [[ "${BACKEND_CHANGED}" == true ]]; then
if [[ "${REQUIRED_SCOPE}" == backend-only ]]; then
  compose --profile release pull backend booking-sms-reminders migrate
elif [[ "${REQUIRED_SCOPE}" == backend-admin ]]; then
  compose --profile release pull backend booking-sms-reminders migrate admin-app
elif [[ "${REQUIRED_SCOPE}" == backend-admin-shop ]]; then
  compose --profile release pull backend booking-sms-reminders migrate admin-app shop
elif [[ "${REQUIRED_SCOPE}" == backend-shop ]]; then
  compose --profile release pull backend booking-sms-reminders migrate shop
else
  compose --profile release pull
fi
preflight_sentry_store
schema_pair="$(python3 "${CUTOVER}" schema-pair)"
read -r source_schema target_schema <<< "${schema_pair}"
[[ "${source_schema}" =~ ^[a-z0-9_]+$ && "${target_schema}" =~ ^[a-z0-9_]+$ ]]
# Reject the still-pinned old backend before touching running writers.
compose --profile release run --rm --no-deps --entrypoint python migrate -c \
  'try:
    import sys
    from app.core.config import Settings
    settings = Settings()
    import app.core.proxy_trust
    import app.core.migration_readiness
    import app.core.background_workers
    import app.services.master_mono
    import app.services.mono_checkbox_poll
    import app.utils.backfill_product_names_en
    import app.utils.backfill_category_names_en
    import app.services.shop_online_payment
    import app.utils.backfill_shop_content_en
    import app.dependencies.shop_input
    import app.core.shop_request_size
    import app.services.checkout_reminders
    import app.services.checkout_reminder_email
    import app.services.checkout_reminder_smtp
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    if ScriptDirectory.from_config(Config("alembic.ini")).get_heads() != [sys.argv[1]]:
        raise RuntimeError("Unexpected migration head")
except Exception:
    raise SystemExit("Backend release preflight failed: settings, modules or schema contract unavailable") from None

if sys.argv[1] == "0188_catalog_attributes":
    try:
        from sqlalchemy import create_engine, text
        engine = create_engine(settings.sqlalchemy_sync_database_uri, connect_args={"connect_timeout": 5})
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                connection.exec_driver_sql("SET LOCAL statement_timeout = 5000")
                available = connection.execute(text("""
                    SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = :extension)
                        OR (has_database_privilege(current_database(), :permission)
                            AND has_schema_privilege(:schema, :permission)
                            AND EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = :extension))
                """), {"extension": "pg_trgm", "permission": "CREATE", "schema": "public"}).scalar_one()
        finally:
            engine.dispose()
        if not available:
            raise RuntimeError("Required extension is unavailable to the migration role")
    except Exception:
        raise SystemExit("Backend release preflight failed: the migration role cannot use pg_trgm; no writers stopped") from None' "${target_schema}"
if [[ "${REQUIRED_SCOPE}" == backend-only ]]; then
  # This runtime-only scope cannot advance a database from an earlier revision.
  source_schema="${target_schema}"
fi
source_matches="$(compose exec -T postgres sh -ec '
  export PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000"
  exec psql -XqAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"
' _ "SELECT count(*) = 1 AND count(*) FILTER (WHERE version_num IN ('${source_schema}', '${target_schema}')) = 1 FROM public.alembic_version")"
[[ "${source_matches}" == t ]] || {
  echo "Expected one live schema head: ${source_schema} or ${target_schema}; no writers stopped." >&2
  exit 1
}
start_cutover_lease
python3 "${CUTOVER}" verify-lease --release "${ROOT_DIR}"
mkdir -p "${APP_DIR}/backups" "${APP_DIR}/releases"
BACKUP_DIR="$(mktemp -d "${APP_DIR}/backups/pilot-XXXXXXXX")"
export BACKUP_DIR
python3 "${CUTOVER}" prepare --release "${ROOT_DIR}"
printf 'release=%s\nbackup=%s\n' "${ROOT_DIR}" "${BACKUP_DIR}" > "${RECOVERY_MARKER}"
WRITERS_STOPPING=true
compose stop --timeout 90 booking-sms-reminders backend
remaining="$(compose ps --status running --services)"
if printf '%s\n' "${remaining}" | grep -Eq '^(backend|booking-sms-reminders)$'; then
  echo 'Database writers did not stop' >&2
  false
fi
python3 "${CUTOVER}" pause --release "${ROOT_DIR}"
bash "${ROOT_DIR}/scripts/backup-db.sh"
bash "${ROOT_DIR}/scripts/backup-files.sh"
python3 "${ROOT_DIR}/scripts/backup-manifest.py" "${BACKUP_DIR}"
if [[ "${REQUIRED_SCOPE}" == backend-only ]]; then
  compose --profile release run --rm --no-deps -e 'PGOPTIONS=-c default_transaction_read_only=on' migrate
else
  compose --profile release run --rm --no-deps migrate
fi
compose --profile release run --rm --no-deps --entrypoint python migrate -m app.core.migration_readiness
if [[ "${REQUIRED_SCOPE}" == backend-only ]]; then
  compose up -d --no-deps backend booking-sms-reminders
elif [[ "${REQUIRED_SCOPE}" == backend-admin ]]; then
  compose up -d --no-deps backend booking-sms-reminders admin-app
elif [[ "${REQUIRED_SCOPE}" == backend-admin-shop ]]; then
  compose up -d --no-deps backend booking-sms-reminders admin-app shop
elif [[ "${REQUIRED_SCOPE}" == backend-shop ]]; then
  compose up -d --no-deps backend booking-sms-reminders shop
else
  compose up -d --remove-orphans
fi
else
  if [[ -z "${REQUIRED_SCOPE}" ]]; then
    admin_only_image="$(python3 "${ROOT_DIR}/scripts/admin-only-release.py" "${PREVIOUS_RELEASE}" "${ROOT_DIR}")"
  fi
  if [[ -n "${admin_only_image}" ]]; then
    export ADMIN_APP_IMAGE="${admin_only_image}"
    if [[ "${REQUIRED_SCOPE}" == public-site ]]; then
      compose pull public-site
    elif [[ "${REQUIRED_SCOPE}" == public-admin ]]; then
      compose pull public-site admin-app
    elif [[ "${REQUIRED_SCOPE}" == shop-seo ]]; then
      compose pull public-site shop caddy
    elif [[ "${REQUIRED_SCOPE}" == shop-ingress ]]; then
      compose pull shop caddy
    elif [[ "${REQUIRED_SCOPE}" == admin-shop ]]; then
      compose pull admin-app shop
    elif [[ "${REQUIRED_SCOPE}" == backend-admin-shop ]]; then
      compose pull admin-app shop
    else
      compose pull admin-app
    fi
  else
    compose pull public-site blog admin-app shop caddy
  fi
  # Do not recreate API/reminders or apply backend config on frontend-only releases.
  compose exec -T backend python -m app.core.migration_readiness
  if [[ -n "${admin_only_image}" ]]; then
    # Only Shop ingress changes require replacing Caddy's release mount.
    if [[ "${REQUIRED_SCOPE}" == public-site ]]; then
      compose up -d --no-deps public-site
    elif [[ "${REQUIRED_SCOPE}" == public-admin ]]; then
      compose up -d --no-deps public-site admin-app
    elif [[ "${REQUIRED_SCOPE}" == shop-seo ]]; then
      compose up -d --no-deps public-site shop caddy
    elif [[ "${REQUIRED_SCOPE}" == shop-ingress ]]; then
      compose up -d --no-deps shop caddy
    elif [[ "${REQUIRED_SCOPE}" == admin-shop ]]; then
      compose up -d --no-deps admin-app shop
    elif [[ "${REQUIRED_SCOPE}" == backend-admin-shop ]]; then
      compose up -d --no-deps admin-app shop
    else
      compose up -d --no-deps admin-app
    fi
  else
    compose up -d --no-deps public-site blog admin-app shop caddy
  fi
fi
for service in postgres backend booking-sms-reminders public-site blog admin-app shop caddy; do
  healthy=false
  for ((attempt=0; attempt<36; attempt++)); do
    cid="$(compose ps -q "${service}")"
    if [[ -n "${cid}" ]]; then
      state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${cid}")"
      case "${state}" in
        healthy|running) healthy=true; break ;;
        unhealthy|exited|dead) break ;;
      esac
    fi
    sleep 5
  done
  if [[ "${healthy}" != true ]]; then echo "Service not ready: ${service}" >&2; false; fi
done
if [[ "${BACKEND_CHANGED}" == false ]]; then
  bash "${ROOT_DIR}/scripts/verify-release-runtime.sh" "${ROOT_DIR}"
  ln -sfn "${ROOT_DIR}" "${CURRENT_LINK}"
  echo "Frontend-only deployment completed: ${ROOT_DIR}; backend and writers unchanged."
  exit 0
fi
printf 'phase=pending_acceptance\n' >> "${RECOVERY_MARKER}"
python3 "${CUTOVER}" paused --release "${ROOT_DIR}"
PAUSED_VERIFIED=true
python3 "${CUTOVER}" resume-under-lock --release "${ROOT_DIR}"
bash "${ROOT_DIR}/scripts/verify-release-runtime.sh" "${ROOT_DIR}"
python3 "${CUTOVER}" accepted --release "${ROOT_DIR}"
ln -sfn "${ROOT_DIR}" "${CURRENT_LINK}"
python3 "${CUTOVER}" switched --release "${ROOT_DIR}"
rm "${RECOVERY_MARKER}"
WRITERS_STOPPING=false
echo "Backend deployment accepted on the server: ${ROOT_DIR}."
