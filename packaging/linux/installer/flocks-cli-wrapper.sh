#!/usr/bin/env bash
# Run the packaged Flocks CLI with the service environment (installed as /usr/local/bin/flocks).
# As root it switches to the service user so `sudo flocks status|logs` talk to the running service.
# Where flocks.service runs this install, `sudo flocks start|stop|restart` go through systemctl and
# `sudo flocks update` hands the service it restarted back to the unit: a service started from a
# login shell misses the unit's limits (LimitNOFILE) and lives in that login's session, and a stop
# done beside systemd leaves the oneshot unit "active", so a later `systemctl start flocks` did nothing.
set -euo pipefail
ENV_FILE="@ENV_FILE@"
FLOCKS_CLI="@FLOCKS_CLI@"
SERVICE_USER="@SERVICE_USER@"
UNIT="flocks.service"
# Commands target the installed service, so candidate credentials inherited
# from an operator shell must not conflict with its DSN/DSN_FILE choice.
unset FLOCKS_DB_BACKEND FLOCKS_DB_DSN FLOCKS_DB_DSN_FILE

# the service user cannot necessarily read root's current directory, so start from the repo dir
IN_SERVICE=(runuser -u "$SERVICE_USER" -- bash -c 'set -a; . "$0" || exit 97; FLOCKS_RUN_BY_ROOT=1; set +a; cd "${FLOCKS_REPO_ROOT:-/}" 2>/dev/null || cd /; exec "$@"' "$ENV_FILE")
AS_SERVICE_USER=("${IN_SERVICE[@]}" "$FLOCKS_CLI")

# The command the unit runs as loaded, drop-ins applied: `systemctl show` prints it as
# "ExecStart={ path=<program> ; argv[]=<program> <args> ; ... }", nothing when the unit does not exist.
unit_runs_this_install() {
  command -v systemctl >/dev/null 2>&1 &&
    systemctl show -p ExecStart "$UNIT" 2>/dev/null | grep -qF "path=$FLOCKS_CLI ; argv[]=$FLOCKS_CLI start "
}

# Whether processes run in the unit's control group: none when the service is down or runs beside it.
unit_holds_service() {
  local tasks
  tasks="$(systemctl show -p TasksCurrent "$UNIT" 2>/dev/null || true)"
  [[ "${tasks#TasksCurrent=}" =~ ^[1-9][0-9]{0,8}$ ]]
}

# Stop the service wherever it runs, then let systemd start it. Arguments: the CLI's own options.
# A port of a managed install is refused before the stop: the start after it would be, and nothing run.
restart_under_unit() {
  local refused=0
  "${IN_SERVICE[@]}" "${FLOCKS_CLI%/*}/python" -c '
import sys
from flocks.cli.service_manager import ServiceError, refuse_port_of_managed_install
try:
    refuse_port_of_managed_install()
except ServiceError as error:
    print(f"[flocks] error: {error}", file=sys.stderr)
    sys.exit(90)' || refused=$?
  [[ "$refused" -ne 90 ]] || exit 1
  "${AS_SERVICE_USER[@]}" "$@" stop
  echo "[flocks] systemctl restart $UNIT" >&2
  systemctl restart "$UNIT" || {
    echo "[flocks] flocks 服务启动失败，请查看: journalctl -u flocks -n 100 --no-pager" >&2
    exit 1
  }
}

if [[ "$(id -u)" -eq 0 && "$SERVICE_USER" != "root" ]]; then
  # The command and what precedes it: the CLI's own options (main_callback in flocks/cli/main.py) or "--".
  # Positions, not an array of the arguments: "${empty[@]}" fails under `set -u` before bash 4.4.
  at=1
  while (( at <= $# )); do
    case "${!at}" in
      --print-logs|--log-level=*) at=$((at + 1)) ;;
      --log-level) at=$((at + 2)) ;;
      --) at=$((at + 1)); break ;;
      *) break ;;
    esac
  done
  cmd=""
  if (( at <= $# )); then cmd="${!at}"; fi
  if [[ "$cmd" =~ ^(start|restart|stop|update)$ ]] && unit_runs_this_install; then
    # --help and --server-only as the CLI reads them: not as the value of the option before them
    # (start/restart in flocks/cli/main.py), and no option after "--"
    help=0 backend_only=0 value_next=0
    for arg in "${@:at+1}"; do
      if [[ "$value_next" -eq 1 ]]; then value_next=0; continue; fi
      case "$arg" in
        --) break ;;
        --help) help=1 ;;
        --server-only) backend_only=1 ;;
        -h|-p|--host|--port|--server-host|--server-port|--webui-host|--webui-port) value_next=1 ;;
      esac
    done
    case "$cmd" in
      start|restart)
        # help, and the backend restart agents use, are the CLI's whatever else is passed
        if [[ "$help" -eq 1 || "$backend_only" -eq 1 ]]; then exec "${AS_SERVICE_USER[@]}" "$@"; fi
        for arg in "${@:at+1}"; do
          case "$arg" in
            --no-browser|--skip-webui-build) ;;
            *)
              echo "[flocks] 这台机器的 Flocks 由 systemd（${UNIT}）运行，${cmd} 不接受 ${arg}：地址和端口改 ${ENV_FILE} 里的 FLOCKS_HOST、FLOCKS_PORT，再执行 sudo flocks restart。" >&2
              exit 2 ;;
          esac
        done
        if [[ "$cmd" == "start" ]] && unit_holds_service; then
          exec "${AS_SERVICE_USER[@]}" "${@:1:at-1}" status
        fi
        restart_under_unit "${@:1:at-1}"
        exec "${AS_SERVICE_USER[@]}" "${@:1:at-1}" status ;;
      stop)
        "${AS_SERVICE_USER[@]}" "$@"
        [[ "$help" -eq 1 ]] || systemctl stop "$UNIT"
        exit 0 ;;
      update)
        held=0
        if unit_holds_service; then held=1; fi
        rc=0
        "${AS_SERVICE_USER[@]}" "$@" || rc=$?
        if [[ "$held" -eq 1 ]] && ! unit_holds_service; then
          # the upgrade restarted the service from this shell: put it back under the unit
          restart_under_unit "${@:1:at-1}"
        fi
        exit "$rc" ;;
    esac
  fi
  exec "${AS_SERVICE_USER[@]}" "$@"
fi
if [[ ! -r "$ENV_FILE" ]]; then
  # the arguments are not echoed back: they may carry a secret (admin set-api-token --token ...)
  echo "[flocks] 这台机器的 Flocks 以 ${SERVICE_USER} 账号作为系统服务运行，请在原命令前加 sudo 用 root 执行（sudo flocks …），参数照原样带上。" >&2
  exit 1
fi
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
exec "$FLOCKS_CLI" "$@"
