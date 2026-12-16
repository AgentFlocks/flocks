#!/usr/bin/env bash
#
# Flocks offline installer (runs unattended as root from the self-extracting
# flocks-offline.run). Installs or upgrades /opt/flocks, creates the `flocks`
# service user, writes /etc/flocks/flocks.env, registers a systemd unit, opens the
# service port in firewalld and waits until the WebUI answers.
#
# With FLOCKS_OFFLINE_BASE=<dir> everything goes below <dir>/flocks instead: app/ (what
# /opt/flocks is otherwise), data/ (the service user's home with all data, /var/lib/flocks),
# etc/flocks.env and logs/ (this installer's log). The prebuilt venv names the path the
# package was built at, so installer/relocate.py rewrites it for the new place. Only the
# systemd unit, /usr/local/bin/flocks, the service user and SELinux rules live outside.
#
# Re-running is safe: an existing installation is stopped, its program directories
# are renamed to *.bak-<timestamp> (never deleted) and user data under /var/lib/flocks
# (or <dir>/flocks/data) is left untouched. A re-run finds the directory of the existing
# install by itself; moving an install to another directory is refused.
#
# The package is the open-source edition: it installs offline and upgrades like a source
# install (core updates go online), or by running a newer package. An install it cannot
# take over -- one a supervising process manages, or one carrying a component an earlier
# package or an online upgrade added -- is refused before anything changes.
#
# Optional environment knobs (FLOCKS_OFFLINE_BASE is in the manual, the rest is for operators / CI):
#   FLOCKS_OFFLINE_BASE=/data         install below /data/flocks (the directory must exist; not needed on re-runs)
#   FLOCKS_OFFLINE_PORT=5173          public port (default: the FLOCKS_PORT an existing install already uses, else 5173)
#   FLOCKS_OFFLINE_SKIP_SYSTEMD=1     start with `flocks start` instead of systemd (containers)
#   FLOCKS_OFFLINE_SKIP_FIREWALL=1    do not touch firewalld
#   FLOCKS_OFFLINE_SKIP_START=1       install only, do not start the service
#   FLOCKS_OFFLINE_DRY_RUN=1          print the plan and exit without changing anything
#   FLOCKS_OFFLINE_HEALTH_TIMEOUT=180 seconds to wait for /api/health
#   FLOCKS_OFFLINE_ALLOW_DOWNGRADE=1  install over a newer version (not needed to recover from an online upgrade that never finished)
#   FLOCKS_OFFLINE_SANDBOX=1          also make the machine able to run sandbox mode: install the Docker the package
#                                     carries when the machine has none, let the service user use it, load the sandbox
#                                     image (sandbox/install-docker.sh; without this it is done later, from the
#                                     settings page or by hand)
#   FLOCKS_OFFLINE_SANDBOX_BUTTON=0   leave the root helper behind the settings page's one-click install of Docker
#                                     off (sandbox/setup-helper.sh). With the helper on, the service account can
#                                     have Docker installed and itself let onto it by asking, and an account on
#                                     Docker can act as root on the machine. Off holds across later installs;
#                                     =1 turns it on again

set -Eeuo pipefail
# makeself runs the installer with umask 077; everything we create must be world-readable
umask 022

SRC_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# until the layout is known (see "where to install") the log goes where the default layout keeps it
LOG_FILE="/var/log/flocks-offline-install.log"
SERVICE_USER="flocks"
UNIT_FILE="${FLOCKS_OFFLINE_UNIT_FILE:-/etc/systemd/system/flocks.service}"   # override is for tests only
WRAPPER="${FLOCKS_OFFLINE_WRAPPER:-/usr/local/bin/flocks}"   # override is for tests only
BASE_REQUEST="${FLOCKS_OFFLINE_BASE:-}"
PORT_OVERRIDE="${FLOCKS_OFFLINE_PORT:-}"
DRY_RUN="${FLOCKS_OFFLINE_DRY_RUN:-0}"
HEALTH_TIMEOUT="${FLOCKS_OFFLINE_HEALTH_TIMEOUT:-180}"
STAMP="$(date +%Y%m%d%H%M%S)"
# set once SRC_ROOT is known to be an extracted package and not an install root (see fail)
PAYLOAD_PARKABLE=0

log() {
  local line
  line="[flocks] $*"
  printf '%s\n' "$line"
  if [[ "$DRY_RUN" != "1" ]]; then
    # 2>/dev/null comes first so a refused >> (non-root dry runs, read-only /var/log) stays silent
    printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$line" 2>/dev/null >> "$LOG_FILE" || true
  fi
}
PAYLOAD_ENTRIES="versions.json installer tools flocks cache"
FAILED_DIR_PREFIX="flocks-offline-failed-"
same_dir() { [[ "$(cd "$1" 2>/dev/null && pwd -P)" == "$(cd "$2" 2>/dev/null && pwd -P)" ]]; }
fail() {
  trap - ERR
  # Everything fail() prints goes to stderr. Under `set -E` the ERR trap also fires inside a
  # $(...) substitution; if these lines went to stdout they would become the value of the
  # variable being assigned (and a later fail() would act on that garbage as INSTALL_ROOT).
  {
    log "错误: $*"
    # makeself keeps the --target directory when the installer fails; a later package would
    # untar on top of it and carry files of two versions into the install. Park what is ours —
    # the payload entries only, moved into a subdirectory of the same place. The directory
    # itself is never renamed: with `--target /var/tmp` it is a shared system directory.
    # Nothing is parked before SRC_ROOT has been ruled out as an install root: run from the copy of
    # this script an install keeps in <install root>/installer, parking would move the live program.
    if [[ "$DRY_RUN" != "1" && "$PAYLOAD_PARKABLE" -eq 1 && -d "$SRC_ROOT" ]]; then
      local parked="$SRC_ROOT/$FAILED_DIR_PREFIX$STAMP" entry moved=0
      for entry in $PAYLOAD_ENTRIES; do
        if [[ -e "$SRC_ROOT/$entry" ]]; then
          mkdir -p "$parked" 2>/dev/null || break
          mv "$SRC_ROOT/$entry" "$parked/" 2>/dev/null && moved=1
        fi
      done
      if [[ "$moved" -eq 1 ]]; then
        log "已解包的安装文件移到 ${parked}（可自行清理；下次安装不会与它混在一起）"
      fi
    fi
    log "安装未完成。完整日志: $LOG_FILE"
  } >&2
  exit 1
}
# Any command that would make `set -e` bail out goes through fail() instead: the log gets a
# line saying what died, and the extracted payload is parked like on every other failure.
# Inside a $(...) subshell only that subshell exits; the parent then reports the outer command.
# (BASH_COMMAND / LINENO are read first: anything the trap runs would overwrite them)
trap 'failed_cmd=$BASH_COMMAND; failed_line=$LINENO; if (( BASH_SUBSHELL > 0 )); then exit 1; fi; fail "命令失败: ${failed_cmd}（第 ${failed_line} 行）"' ERR

# ---------------------------------------------------------------------------
# payload facts
# ---------------------------------------------------------------------------
[[ -f "$SRC_ROOT/versions.json" ]] || fail "安装包不完整：缺少 versions.json（${SRC_ROOT}）"
# The architecture check must not depend on the bundled python: on the wrong architecture it
# cannot even start ("Exec format error") and the operator would never see the real reason.
# versions.json is small and flat, so a text read is enough here; python re-reads it below.
json_text_get() { sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$1" | head -n 1; }
# the path the package was built at; its venv names it in shebangs, pyvenv.cfg and the like
BUILD_ROOT="$(json_text_get "$SRC_ROOT/versions.json" install_root)"
BUILD_ROOT="${BUILD_ROOT%/}"
[[ "$BUILD_ROOT" =~ ^(/[A-Za-z0-9._-]+)+$ ]] || fail "versions.json 里的 install_root 无效: $BUILD_ROOT"

installed_layout() {
  # "<install root><TAB><env file><TAB><state>" of the Flocks an earlier run of this installer set up,
  # read from the CLI wrapper every install writes (or the systemd unit). "installed": the program is
  # there. "unfinished": an upgrade stopped half-way (the old program parked as *.bak-*, the new one
  # not moved in yet) or only the env file is left; the next run carries on in the same place.
  # Nothing when the directories it names hold neither. An install at the build root counts even
  # without wrapper or unit.
  local cli="" root="" env="" state=""
  if [[ -f "$WRAPPER" ]] && grep -q '^# Run the packaged Flocks CLI' "$WRAPPER" 2>/dev/null; then
    cli="$(sed -n 's/^FLOCKS_CLI="\(.*\)"$/\1/p' "$WRAPPER" 2>/dev/null | head -n 1 || true)"
    env="$(sed -n 's/^ENV_FILE="\(.*\)"$/\1/p' "$WRAPPER" 2>/dev/null | head -n 1 || true)"
    if [[ "$cli" == /*/flocks/.venv/bin/flocks ]]; then
      root="${cli%/flocks/.venv/bin/flocks}"
    fi
  fi
  if [[ -z "$root" && -f "$UNIT_FILE" ]] && grep -q '(offline installation)' "$UNIT_FILE" 2>/dev/null; then
    root="$(sed -n 's|^WorkingDirectory=\(/.*\)/flocks$|\1|p' "$UNIT_FILE" 2>/dev/null | head -n 1 || true)"
    env="$(sed -n 's/^EnvironmentFile=//p' "$UNIT_FILE" 2>/dev/null | head -n 1 || true)"
  fi
  if [[ -n "$root" ]]; then
    if [[ -f "$root/flocks/pyproject.toml" ]]; then
      state="installed"
    elif [[ -n "$env" && -f "$env" ]] || compgen -G "$root/flocks.bak-*" >/dev/null; then
      state="unfinished"
    else
      root=""
      env=""
    fi
  fi
  if [[ -z "$root" && -f "$BUILD_ROOT/flocks/pyproject.toml" ]]; then
    root="$BUILD_ROOT"
    state="installed"
  fi
  if [[ -n "$root" ]]; then
    printf '%s\t%s\t%s\n' "$root" "$env" "$state"
  fi
}
INSTALLED="$(installed_layout)"
INSTALLED_ROOT="${INSTALLED%%$'\t'*}"
INSTALLED_REST="${INSTALLED#*$'\t'}"
INSTALLED_ENV="${INSTALLED_REST%%$'\t'*}"
INSTALLED_STATE="${INSTALLED_REST#*$'\t'}"

# An install keeps this script in <install root>/installer; run from there, SRC_ROOT is the live
# program. Told by where it is (the build root, the install the wrapper or unit names, the install
# root of the base it was given) and, for an install below a base directory that lost its wrapper,
# by a venv that no longer names the build root. Before any check that can fail: until this has
# passed, fail() parks nothing.
PAYLOAD_VENV_HOME="$(sed -n 's/^home[[:space:]]*=[[:space:]]*//p' "$SRC_ROOT/flocks/.venv/pyvenv.cfg" 2>/dev/null | head -n 1 || true)"
if same_dir "$SRC_ROOT" "$BUILD_ROOT" \
  || { [[ -n "$INSTALLED_ROOT" ]] && same_dir "$SRC_ROOT" "$INSTALLED_ROOT"; } \
  || { [[ -n "$BASE_REQUEST" ]] && same_dir "$SRC_ROOT" "${BASE_REQUEST%/}/flocks/app"; } \
  || [[ -n "$PAYLOAD_VENV_HOME" && "$PAYLOAD_VENV_HOME" != "$BUILD_ROOT/tools/python/bin" ]]; then
  fail "这是已安装实例里保留的安装脚本副本（${SRC_ROOT}/installer），不能直接执行；请重新运行 flocks-offline.run"
fi
PAYLOAD_PARKABLE=1
HOST_ARCH="$(uname -m)"
PKG_ARCH="$(json_text_get "$SRC_ROOT/versions.json" arch)"
if [[ -n "$PKG_ARCH" && "$PKG_ARCH" != "$HOST_ARCH" ]]; then
  fail "安装包是 $PKG_ARCH 版本，这台机器是 $HOST_ARCH"
fi
mounted_noexec() {
  # true when the filesystem holding $1 is mounted noexec: nothing on it can be run
  local opts
  opts="$(findmnt -no OPTIONS --target "$1" 2>/dev/null || true)"
  [[ ",$opts," == *",noexec,"* ]]
}
if mounted_noexec "$SRC_ROOT"; then
  fail "安装包解压在 ${SRC_ROOT}，这个分区挂载了 noexec，里面的程序不能运行；请换到别的目录解压（--target）"
fi
BUNDLED_PY="$SRC_ROOT/tools/python/bin/python3"
[[ -x "$BUNDLED_PY" ]] || fail "安装包不完整：缺少 tools/python"

json_get() {
  "$BUNDLED_PY" - "$1" "$2" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
value = data.get(sys.argv[2], "")
print("true" if value is True else "false" if value is False else value)
PY
}

CORE_VERSION="$(json_get "$SRC_ROOT/versions.json" core_version)"
PKG_ARCH="$(json_get "$SRC_ROOT/versions.json" arch)"

# ---------------------------------------------------------------------------
# where to install
# ---------------------------------------------------------------------------
# By default the build root (/opt/flocks), /var/lib/flocks, /etc/flocks/flocks.env and /var/log;
# with a base directory all of it below <base>/flocks. With FLOCKS_OFFLINE_BASE set the makeself
# header extracts to <base>/flocks/app/.staging (build-offline-run.sh): keep the two in step.
set_layout() {
  BASE="$1"
  if [[ -n "$BASE" ]]; then
    INSTALL_ROOT="$BASE/flocks/app"
    DATA_HOME="$BASE/flocks/data"
    ENV_FILE="$BASE/flocks/etc/flocks.env"
    LOG_FILE="$BASE/flocks/logs/flocks-offline-install.log"
  else
    INSTALL_ROOT="$BUILD_ROOT"
    DATA_HOME="/var/lib/flocks"
    ENV_FILE="/etc/flocks/flocks.env"
    LOG_FILE="/var/log/flocks-offline-install.log"
  fi
}
base_problem() {
  # prints why $1 cannot be the base directory, nothing when it can. The path ends up in sed
  # replacements, the systemd unit and shebangs, hence the plain character set; at 90 characters
  # "#!<base>/flocks/app/flocks/.venv/bin/python" stays within the 127 bytes older kernels read.
  # With $2=existing (the base an install already uses) the rules on where it may be are skipped.
  local base="$1"
  if [[ -z "$base" ]]; then
    echo "不能是 /"
  elif [[ "$base" != /* ]]; then
    echo "需要绝对路径，例如 /data"
  elif [[ ! "$base" =~ ^(/[A-Za-z0-9._-]+)+$ ]]; then
    echo "只能由字母、数字和 . _ - / 组成"
  elif [[ "$base/" == */./* || "$base/" == */../* ]]; then
    echo "不能含 . 或 .. 这样的路径段"
  elif (( ${#base} > 90 )); then
    echo "路径太长（最多 90 个字符）"
  elif [[ "${2:-}" != "existing" ]]; then
    case "$base" in
      /tmp|/tmp/*|/var/tmp|/var/tmp/*|/run|/run/*) echo "${base} 下的文件会被系统定期清理" ;;
      /dev|/dev/*|/proc|/proc/*|/sys|/sys/*|/boot|/boot/*) echo "不能装在 ${base} 下" ;;
      *)
        if [[ "$base/flocks/app/" == "$BUILD_ROOT/"* || "$BUILD_ROOT/" == "$base/flocks/app/"* ]]; then
          echo "会和默认安装目录 ${BUILD_ROOT} 套在一起"
        fi ;;
    esac
  fi
}
if [[ -n "$BASE_REQUEST" ]]; then
  BASE_REQUEST="${BASE_REQUEST%/}"
  if [[ -n "$INSTALLED_ROOT" && "$INSTALLED_ROOT" == "$BASE_REQUEST/flocks/app" ]]; then
    base_error="$(base_problem "$BASE_REQUEST" existing)"
  else
    base_error="$(base_problem "$BASE_REQUEST")"
  fi
  if [[ -z "$base_error" && "$DRY_RUN" != "1" ]]; then
    if [[ ! -d "$BASE_REQUEST" ]]; then
      base_error="目录不存在，请先建好（或挂载好）"
    elif mounted_noexec "$BASE_REQUEST"; then
      base_error="所在分区挂载了 noexec，程序不能从这里运行"
    fi
  fi
  if [[ -n "$base_error" ]]; then
    fail "FLOCKS_OFFLINE_BASE=${FLOCKS_OFFLINE_BASE} 不能用：${base_error}。本次未做任何改动"
  fi
  set_layout "$BASE_REQUEST"
elif [[ "$INSTALLED_ROOT" == /*/flocks/app && "$INSTALLED_ENV" == "${INSTALLED_ROOT%/flocks/app}/flocks/etc/flocks.env" ]]; then
  # a re-run without FLOCKS_OFFLINE_BASE upgrades an install that was made with one where it is
  set_layout "${INSTALLED_ROOT%/flocks/app}"
  base_error="$(base_problem "$BASE" existing)"
  # the package unpacked to the default place, so the noexec check on that partition says nothing
  # about this one; found only after the old program is parked, the install would be left half done
  if [[ -z "$base_error" ]] && mounted_noexec "$BASE"; then
    base_error="所在分区挂载了 noexec，程序不能从这里运行，去掉 noexec 重新挂载后再升级"
  fi
  if [[ -n "$base_error" ]]; then
    fail "已安装实例的基目录 ${BASE} 没法处理：${base_error}。本次未做任何改动"
  fi
  if [[ "$INSTALLED_STATE" == "unfinished" ]]; then
    log "上次在基目录 ${BASE} 下的安装或升级没有做完，按原目录接着装（下次带上 FLOCKS_OFFLINE_BASE=${BASE}，安装包就直接解压到 ${BASE} 下）"
  else
    log "Flocks 装在基目录 ${BASE} 下，按原目录升级（下次可以带上 FLOCKS_OFFLINE_BASE=${BASE}，安装包就直接解压到 ${BASE} 下）"
  fi
else
  set_layout ""
fi
DATA_HOME="${FLOCKS_OFFLINE_DATA_HOME:-$DATA_HOME}"   # override is for tests only
ENV_FILE="${FLOCKS_OFFLINE_ENV_FILE:-$ENV_FILE}"   # override is for tests only
# an install is upgraded where it is; moving it somewhere else is not something a package does
if [[ -n "$INSTALLED_ROOT" && "$INSTALLED_ROOT" != "$INSTALL_ROOT" ]] && ! same_dir "$INSTALLED_ROOT" "$INSTALL_ROOT"; then
  installed_where="$INSTALLED_ROOT"
  let_go=""
  if [[ "$INSTALLED_STATE" == "unfinished" ]]; then
    # nothing of the old program is left to run: say what ties the machine to it
    installed_where="${INSTALLED_ROOT}，上次安装或升级没有做完"
    # only what an earlier run of this installer wrote (the markers installed_layout reads)
    leftovers=""
    if [[ -f "$WRAPPER" ]] && grep -q '^# Run the packaged Flocks CLI' "$WRAPPER" 2>/dev/null; then
      leftovers="$WRAPPER"
    fi
    if [[ -f "$UNIT_FILE" ]] && grep -q '(offline installation)' "$UNIT_FILE" 2>/dev/null; then
      leftovers="${leftovers:+$leftovers }$UNIT_FILE"
    fi
    if [[ -n "$INSTALLED_ENV" && -f "$INSTALLED_ENV" ]]; then
      leftovers="${leftovers:+$leftovers }$INSTALLED_ENV"
    fi
    let_go="确定不要旧实例了，先把 ${leftovers:-旧实例留下的文件} 改名挪走再装。"
  fi
  if [[ -n "$BASE_REQUEST" && "$INSTALLED_STATE" == "unfinished" ]]; then
    fail "这台机器上已经装了 Flocks（${installed_where}），安装包不会把它搬到 ${INSTALL_ROOT}；去掉 FLOCKS_OFFLINE_BASE 重跑会在原目录接着装。${let_go}本次未做任何改动"
  elif [[ -n "$BASE_REQUEST" ]]; then
    fail "这台机器上已经装了 Flocks（${installed_where}），安装包不会把它搬到 ${INSTALL_ROOT}；升级请去掉 FLOCKS_OFFLINE_BASE 重跑，会按原目录升级。本次未做任何改动"
  fi
  fail "这台机器上已经装了 Flocks（${installed_where}），目录布局和这个安装包对不上，不能按原目录升级。${let_go}本次未做任何改动"
fi
if [[ -n "$INSTALLED_ENV" && "$INSTALLED_ENV" != "$ENV_FILE" ]]; then
  fail "这台机器上的 Flocks 用的配置文件是 ${INSTALLED_ENV}，不是 ${ENV_FILE}，不能按原目录升级。本次未做任何改动"
fi
if [[ "$DRY_RUN" != "1" && -n "$BASE" ]]; then
  mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true
fi
REPO_DIR="$INSTALL_ROOT/flocks"
VENV_BIN="$REPO_DIR/.venv/bin"
FLOCKS_CLI="$VENV_BIN/flocks"
UV_BIN="$INSTALL_ROOT/tools/uv/uv"
MIGRATE_HELPER="$SRC_ROOT/installer/migrate_data.py"
[[ -f "$MIGRATE_HELPER" ]] || fail "安装包不完整：缺少 installer/migrate_data.py"
# The data root is the FLOCKS_ROOT an existing installation already runs with (the env merge
# below keeps that line), else the default. The checks on what the install carries, the data
# dirs and the migration of a previous installation's data all use this one value.
DATA_ROOT="$DATA_HOME/.flocks"
CONFIGURED_ROOT=""
if ! CONFIGURED_ROOT="$("$BUNDLED_PY" "$MIGRATE_HELPER" env-root "$ENV_FILE")"; then
  fail "$CONFIGURED_ROOT"
fi
if [[ -n "$CONFIGURED_ROOT" ]]; then
  DATA_ROOT="$CONFIGURED_ROOT"
fi
# written when a component outside this package was installed into the venv (an earlier package
# that carried it, or its own online upgrade); this package would leave it out
COMPONENT_MARKER_PATTERN="run/*-bundle-installed.json"
# ...except the Python enterprise package of before (flockspro, 2026.10 and earlier): it is carried
# into the new venv, as `flocks update` keeps it on an online install, and the end of the run says
# where the enterprise edition went (a separate installer now, flockspro-<release>.run).
PREVIOUS_PRO_MARKER="run/pro-bundle-installed.json"
# the venv names the build root: anywhere else it is rewritten (after the last refusal, in staging)
RELOCATE=0
if [[ "$INSTALL_ROOT" != "$BUILD_ROOT" ]]; then
  RELOCATE=1
  if [[ ! -f "$SRC_ROOT/installer/relocate.py" || ! -f "$SRC_ROOT/installer/relocate.list" ]]; then
    fail "这个安装包只能装到 ${BUILD_ROOT}（没有 installer/relocate.list），不支持换目录。本次未做任何改动"
  fi
fi

# ---------------------------------------------------------------------------
# preflight
# ---------------------------------------------------------------------------
# One effective port for the env file, firewalld, the health check and the final URL:
# an explicit FLOCKS_OFFLINE_PORT wins, then the FLOCKS_PORT an existing install already
# runs on (a re-run must not silently fall back to 5173), then the default.
valid_port() { [[ "$1" =~ ^[0-9]+$ ]] && (( $1 >= 1 && $1 <= 65535 )); }
if [[ -n "$PORT_OVERRIDE" ]]; then
  valid_port "$PORT_OVERRIDE" || fail "FLOCKS_OFFLINE_PORT 无效: ${PORT_OVERRIDE}（需要 1-65535 的端口号）"
  PORT="$PORT_OVERRIDE"
else
  PORT="$(sed -n 's/^FLOCKS_PORT=//p' "$ENV_FILE" 2>/dev/null | tail -n 1 | tr -d '[:space:]"'"'"'' || true)"
  if [[ -n "$PORT" ]] && ! valid_port "$PORT"; then
    log "警告: ${ENV_FILE} 里的 FLOCKS_PORT=${PORT} 无效，改用 5173（会改写该行）"
    PORT=""
    PORT_OVERRIDE=5173   # rewrite the broken value; the service cannot start with it
  fi
  [[ -n "$PORT" ]] || PORT=5173
fi

[[ "$HOST_ARCH" == "$PKG_ARCH" ]] || fail "安装包是 $PKG_ARCH 版本，这台机器是 $HOST_ARCH"

if [[ "$DRY_RUN" != "1" && "$(id -u)" -ne 0 ]]; then
  fail "需要 root 权限，请用 sudo 执行"
fi

# the service runs as an unprivileged user that must get through the base directory and every
# directory above it (below it everything is ours); probe as that user, or as nobody before it exists
if [[ "$DRY_RUN" != "1" && -n "$BASE" ]]; then
  probe_user="$SERVICE_USER"
  getent passwd "$probe_user" >/dev/null 2>&1 || probe_user="nobody"
  if getent passwd "$probe_user" >/dev/null 2>&1; then
    probe_dir="$BASE"
    while :; do
      if ! runuser -u "$probe_user" -- test -x "$probe_dir" 2>/dev/null; then
        fail "服务用户 ${SERVICE_USER} 进不了 ${probe_dir}（$(stat -c '%A %U:%G' "$probe_dir" 2>/dev/null || true)），请先放开，例如 chmod o+x ${probe_dir}。本次未做任何改动"
      fi
      [[ "$probe_dir" != "/" ]] || break
      probe_dir="$(dirname "$probe_dir")"
    done
  fi
fi

HAVE_SYSTEMD=1
if [[ "${FLOCKS_OFFLINE_SKIP_SYSTEMD:-0}" == "1" ]] || ! command -v systemctl >/dev/null 2>&1 || [[ ! -d /run/systemd/system ]]; then
  HAVE_SYSTEMD=0
fi

EXISTING_INSTALL=0
if [[ -f "$REPO_DIR/pyproject.toml" ]]; then
  EXISTING_INSTALL=1
fi

payload_kb() { du -sk "$SRC_ROOT" 2>/dev/null | awk '{print $1}'; }
free_kb() {
  local probe="$1"
  while [[ ! -d "$probe" ]]; do probe="$(dirname "$probe")"; done
  df -Pk "$probe" | awk 'NR==2 {print $4}'
}
NEED_KB="$(payload_kb)"
HAVE_KB="$(free_kb "$INSTALL_ROOT")"
if [[ -n "$NEED_KB" && -n "$HAVE_KB" ]] && (( HAVE_KB < NEED_KB + 512000 )); then
  fail "磁盘空间不足：$INSTALL_ROOT 所在分区剩余 $((HAVE_KB/1024)) MB，至少需要 $(((NEED_KB+512000)/1024)) MB"
fi

port_in_use() {
  if command -v ss >/dev/null 2>&1; then
    ss -Hltn "( sport = :$PORT )" 2>/dev/null | grep -q .
  else
    "$BUNDLED_PY" - "$PORT" <<'PY'
import socket, sys
s = socket.socket()
try:
    s.bind(("0.0.0.0", int(sys.argv[1])))
except OSError:
    sys.exit(0)
sys.exit(1)
PY
  fi
}

# A data root without user data (the first offline install on this machine) gets a copy of the
# previous installation's data: FLOCKS_OFFLINE_MIGRATE_FROM, else the FLOCKS_ROOT the installer
# was started with, else the default ~/.flocks of the local users (several → stop and ask).
# The source directory is only ever read.
MIGRATE_FROM=""
if ! MIGRATE_FROM="$("$BUNDLED_PY" "$MIGRATE_HELPER" plan --target "$DATA_ROOT" \
    --explicit "${FLOCKS_OFFLINE_MIGRATE_FROM:-}" --env-root "${FLOCKS_ROOT:-}" --sudo-user "${SUDO_USER:-}")"; then
  fail "$MIGRATE_FROM"
fi

log "Flocks 离线安装 ${CORE_VERSION} (${PKG_ARCH}) → ${INSTALL_ROOT}"
if [[ "$EXISTING_INSTALL" -eq 1 ]]; then
  log "检测到已安装的 Flocks，将升级并保留 ${DATA_ROOT} 下的数据"
elif port_in_use; then
  if [[ -n "$MIGRATE_FROM" ]]; then
    fail "端口 ${PORT} 已被占用，多半是使用 ${MIGRATE_FROM} 的旧 Flocks 还在运行：请先以原来的用户执行 flocks stop 再安装，数据会自动带过来。本次未做任何改动"
  fi
  fail "端口 ${PORT} 已被其他程序占用，且没有检测到旧的 Flocks 安装；请先释放端口再安装"
fi
if [[ -n "$MIGRATE_FROM" ]]; then
  MIGRATE_SIZE=""
  if ! MIGRATE_SIZE="$("$BUNDLED_PY" "$MIGRATE_HELPER" check --source "$MIGRATE_FROM" --target "$DATA_ROOT")"; then
    fail "$MIGRATE_SIZE"
  fi
  log "检测到旧的 Flocks 数据 ${MIGRATE_FROM}（约 ${MIGRATE_SIZE}），将拷贝到 ${DATA_ROOT}，原目录不动"
fi

version_older() {
  # true when $1 < $2; calendar versions like v2026.9.23 (a leading "v" and non-numeric tails are ignored)
  "$BUNDLED_PY" - "$1" "$2" <<'PYVER'
import re, sys
def key(version):
    return tuple(int(re.match(r"\d*", part).group() or 0) for part in re.split(r"[.\-+]", version.strip().lstrip("vV")))
sys.exit(0 if key(sys.argv[1]) < key(sys.argv[2]) else 1)
PYVER
}
unfinished_upgrade_to() {
  # succeeds (printing "<phase> <failed_stage>") when the updater's last upgrade targeted $1, never
  # reached "done" and started from a version this package ($2) is not older than: the handoff swaps
  # the source in first and leaves it there when uv sync / npm fail afterwards, it does not roll back
  "$BUNDLED_PY" - "$DATA_ROOT/run/upgrade-result.json" "$1" "$2" <<'PYRES'
import json, re, sys
def key(version):
    return tuple(int(re.match(r"\d*", part).group() or 0) for part in re.split(r"[.\-+]", str(version).strip().lstrip("vV")))
try:
    result = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(1)
if not isinstance(result, dict) or result.get("phase") not in ("failed", "running"):
    sys.exit(1)
previous = str(result.get("current_version") or "").strip()
if not previous or key(result.get("version") or "") != key(sys.argv[2]) or key(sys.argv[3]) < key(previous):
    sys.exit(1)
print(result.get("phase"), result.get("failed_stage") or "-")
PYRES
}
# An install that upgraded online (core updates in the WebUI) may already be newer than this
# package: re-running an older package would put old code on data that newer code has already used.
# Let it through only when that newer version never finished installing and this package is not older
# than what ran before it (re-running the package is the recovery then), or when the operator asks for
# it with FLOCKS_OFFLINE_ALLOW_DOWNGRADE=1.
if [[ "$EXISTING_INSTALL" -eq 1 ]]; then
  INSTALLED_VERSION="$(sed -n 's/^version[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$REPO_DIR/pyproject.toml" | head -n 1 || true)"
  if [[ -n "$INSTALLED_VERSION" ]] && version_older "$CORE_VERSION" "$INSTALLED_VERSION"; then
    if upgrade_state="$(unfinished_upgrade_to "$INSTALLED_VERSION" "$CORE_VERSION")"; then
      log "上次在线升级到 ${INSTALLED_VERSION} 没有完成（${upgrade_state}），按安装包 ${CORE_VERSION} 恢复"
      case "$upgrade_state" in
        running*|*" start") log "警告: 上次升级可能已经用 ${INSTALLED_VERSION} 启动过，它改过的数据不会跟着回退" ;;
      esac
    elif [[ "${FLOCKS_OFFLINE_ALLOW_DOWNGRADE:-0}" == "1" ]]; then
      log "警告: 按 FLOCKS_OFFLINE_ALLOW_DOWNGRADE=1 从 ${INSTALLED_VERSION} 回退到 ${CORE_VERSION}；新版本改过的数据不会跟着回退"
    else
      fail "这台机器上已经是 ${INSTALLED_VERSION}（可能在页面上在线升级过），比安装包的 ${CORE_VERSION} 新；用旧安装包覆盖会让程序比数据旧，请换用不低于 ${INSTALLED_VERSION} 的安装包，确认要回退就加 FLOCKS_OFFLINE_ALLOW_DOWNGRADE=1 重跑。本次未做任何改动"
    fi
  fi
fi
# The same holds for data brought over from another installation: it may have been used by a newer
# version (upgraded online there). The updater's version marker is the only version a data directory
# carries; the marker rewrite further down would otherwise hide it.
if [[ -n "$MIGRATE_FROM" && -f "$MIGRATE_FROM/version/.current_version" ]]; then
  MIGRATE_VERSION="$(tr -d '[:space:]' < "$MIGRATE_FROM/version/.current_version" || true)"
  if [[ -n "$MIGRATE_VERSION" ]] && version_older "$CORE_VERSION" "$MIGRATE_VERSION"; then
    if [[ "${FLOCKS_OFFLINE_ALLOW_DOWNGRADE:-0}" == "1" ]]; then
      log "警告: 按 FLOCKS_OFFLINE_ALLOW_DOWNGRADE=1 把 ${MIGRATE_VERSION} 用过的数据 ${MIGRATE_FROM} 迁给 ${CORE_VERSION}；新版本改过的数据不会跟着回退"
    else
      fail "要迁移的旧数据 ${MIGRATE_FROM} 已经被 ${MIGRATE_VERSION} 用过（可能在页面上在线升级过），比安装包的 ${CORE_VERSION} 新；旧程序用新数据可能出错，请换用不低于 ${MIGRATE_VERSION} 的安装包，确认要这样迁就加 FLOCKS_OFFLINE_ALLOW_DOWNGRADE=1 重跑。本次未做任何改动"
    fi
  fi
fi

# Installs this package must not take over, refused before anything changes: one a supervising
# process manages (its upgrades are that process's business, and it would start the old program
# again), and one whose venv carries a component this package does not -- replacing the venv
# would drop it without a word. The same holds for data brought over from such an install.
# "Managed" is read the way the runtime reads it (flocks/updater/deploy.py declared_managed):
# FLOCKS_DEPLOY_MODE in the service environment, or the top-level "mode" of the data root's
# config/deployment.json, either one stripped and lower-cased. Prints where it is declared, nothing
# when it is not; it always exits 0, so the substitution below never trips the ERR trap.
managed_declaration() {
  "$BUNDLED_PY" - "$1" "${2:-}" <<'PY'
import json, sys
root, env_file = sys.argv[1], sys.argv[2]
try:
    payload = json.load(open(f"{root}/config/deployment.json", encoding="utf-8"))
except (OSError, ValueError):
    payload = None
mode = payload.get("mode") if isinstance(payload, dict) else None
if isinstance(mode, str) and mode.strip().lower() == "managed":
    print(f"{root}/config/deployment.json")
elif env_file:
    try:
        lines = open(env_file, encoding="utf-8").read().splitlines()
    except (OSError, ValueError):
        lines = []
    # the last assignment is the one the service gets
    mode = None
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() == "FLOCKS_DEPLOY_MODE":
            mode = value.strip().strip("\"'").strip().lower()
    if mode == "managed":
        print(env_file)
PY
}
# The same for one that keeps its data elsewhere: its manager declares it for the whole machine
# (deploy.py managed_installs). Prints its program directory when its service has the port this
# install is going to use; nothing when it is gone, or when FLOCKS_ALLOW_BESIDE_MANAGED=1 says both
# are wanted. Always exits 0.
managed_install_on_port() {
  "$BUNDLED_PY" - "$SRC_ROOT/flocks/flocks/updater/deploy.py" "$1" <<'PY'
import importlib.util, sys
try:
    spec = importlib.util.spec_from_file_location("_flocks_deploy", sys.argv[1])
    deploy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deploy)
    found = None if deploy.beside_managed_allowed() else deploy.managed_install_on_port(int(sys.argv[2]))
except Exception:
    found = None
if found is not None:
    print(found.install_root)
PY
}
# This package runs on SQLite only. An install on another database (set up by another package
# or an extension) keeps its data there, and its settings would make the new
# program refuse to start; it is refused here, before anything changes. Decided by the new
# program's own rule (flocks/db_backend.py backend_choice, loaded from this package) on the
# environment the service will get: its env file over the first .env the program loads
# (flocks/startup_env.py). Data brought over from another install is judged by its own
# config/database.json. Prints why it is refused, nothing for SQLite; always exits 0.
database_declaration() {
  "$BUNDLED_PY" - "$SRC_ROOT/flocks" "$INSTALL_ROOT" "$DATA_HOME" "$1" "${2:-}" <<'PY'
import importlib.util, os, sys
from pathlib import Path
source_tree, install_root, data_home, root, env_file = sys.argv[1:6]
try:
    spec = importlib.util.spec_from_file_location("_installer_db_backend", Path(source_tree) / "flocks" / "db_backend.py")
    db_backend = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = db_backend
    spec.loader.exec_module(db_backend)
except Exception as exc:  # a package without it is broken: say so rather than guess
    print(f"的数据库设置无法检查（安装包里的 flocks/db_backend.py 读不了：{type(exc).__name__}）")
    raise SystemExit(0)

def read_env(path):
    values = {}
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except (OSError, ValueError):
        return values
    for line in lines:  # the last assignment is the one the program gets
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export "):]
        key, sep, value = line.partition("=")
        if sep and key.strip() and not key.lstrip().startswith("#"):
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key.strip()] = value
    return values

if env_file:
    environ = read_env(env_file)  # what systemd hands the service: no ${...}, no trailing comments
    environ.setdefault("HOME", data_home)
    # the .env the new program loads: beside its source tree, else the nearest one above it
    program = Path(install_root) / "flocks"
    dotenv_file = next((candidate for candidate in (
        Path(source_tree) / ".env", Path(source_tree) / "flocks" / ".env",
        *(directory / ".env" for directory in (program.parent, *program.parent.parents)),
    ) if candidate.is_file()), None)
    if dotenv_file is not None:
        # Read the way the program reads it (flocks/startup_env.py: python-dotenv's load_dotenv,
        # override=False): ${VAR} from the service environment, trailing comments dropped, and
        # what the service environment already sets wins. python-dotenv comes from this package.
        for directory in sorted((Path(source_tree) / ".venv" / "lib").glob("python*/site-packages")):
            sys.path.insert(0, str(directory))
        try:
            from dotenv.main import DotEnv
        except ImportError:
            print(f"的数据库设置无法检查（{dotenv_file} 要用 python-dotenv 读，安装包里没有）")
            raise SystemExit(0)
        process_environ = dict(os.environ)
        os.environ.clear()
        os.environ.update(environ)
        try:
            loaded = DotEnv(dotenv_file, interpolate=True, override=False, encoding="utf-8").dict()
        finally:
            os.environ.clear()
            os.environ.update(process_environ)
        for key, value in loaded.items():
            if key not in environ and value is not None:
                environ[key] = value
    os.environ["HOME"] = environ["HOME"]  # ~ for a missing FLOCKS_ROOT
else:
    # A migration source is judged in its own root, including a data/ symlink
    # to another disk, never against the installer's or target service's HOME.
    environ = {"FLOCKS_ROOT": root, "FLOCKS_CONFIG_DIR": str(Path(root) / "config")}
try:
    if env_file:
        choice = db_backend.backend_choice(environ)
    else:
        choice = db_backend.persisted_choice(environ) or db_backend.BackendChoice(db_backend.SQLITE, "default")
    # Persisted ownership outlives database.json and the backend package.
    # Check it before any stop, data copy, or program replacement; malformed
    # records are equally unable to authorize this SQLite-only installation.
    db_backend._validate_commitment(choice, environ)
except Exception as exc:
    print(f"的数据库设置读不出来（{type(exc).__name__}: {exc}）")
    raise SystemExit(0)
if choice.backend != db_backend.SQLITE:
    print(f"用的数据库是 {choice.backend}（由 {choice.source} 决定）")
PY
}
managed_here="$(managed_install_on_port "$PORT")"
if [[ -n "$managed_here" ]]; then
  fail "这台机器上已经有一份受管安装（企业版，在 ${managed_here}），它用的就是端口 ${PORT}；再装开源版，两份会抢这个端口。企业版打不开时运行 flocks doctor，或者重新运行一次企业版安装包（同一个版本也行）。确实要两份一起用：用 FLOCKS_OFFLINE_PORT 给这一份换个端口。本次未做任何改动"
fi
for root in "$DATA_ROOT" ${MIGRATE_FROM:+"$MIGRATE_FROM"}; do
  if [[ "$root" == "$DATA_ROOT" ]]; then
    declared_in="$(managed_declaration "$root" "$ENV_FILE")"
    database_in="$(database_declaration "$root" "$ENV_FILE")"
  else
    declared_in="$(managed_declaration "$root")"
    database_in="$(database_declaration "$root")"
  fi
  if [[ -n "$declared_in" ]]; then
    fail "${root} 属于一个由外部管理进程托管的安装（${declared_in} 声明了 managed），它的升级由那个管理进程负责，开源版离线包不能覆盖。本次未做任何改动"
  fi
  if [[ -n "$database_in" ]]; then
    if [[ -e "$root/$PREVIOUS_PRO_MARKER" ]]; then
      fail "${root} 所属的安装${database_in}（老企业版切过库）；本离线包只支持 SQLite。这台机器请用新企业版安装包升级：以 root 执行 bash flockspro-<版本>-<平台>.run，数据库、数据和授权都沿用。本次未做任何改动"
    fi
    fail "${root} 所属的安装${database_in}；本离线包只支持 SQLite，覆盖安装后服务会起不来。请按那套安装原来的方式升级，或先把数据迁回 SQLite 再用本安装包。本次未做任何改动"
  fi
  for marker in "$root"/${COMPONENT_MARKER_PATTERN}; do
    if [[ "$marker" == "$root/$PREVIOUS_PRO_MARKER" ]]; then
      continue
    fi
    if [[ -e "$marker" || -L "$marker" ]]; then
      fail "${root} 所属的安装装过本安装包不带的组件（${marker}），覆盖安装会让它失效；请按该组件提供的方式升级，或先在页面上把它卸掉再用本安装包升级。本次未做任何改动"
    fi
  done
done
PREVIOUS_PRO=0
for root in "$DATA_ROOT" ${MIGRATE_FROM:+"$MIGRATE_FROM"}; do
  if [[ -e "$root/$PREVIOUS_PRO_MARKER" ]]; then
    PREVIOUS_PRO=1
  fi
done
# where its package comes from: as installed in the venv that runs now (parked beside the new one
# below), which is the version the machine runs (an upgrade from the page may have made it newer
# than the bundle); else the newest wheel in the bundle an earlier offline package carried
PREVIOUS_PRO_WHEEL=""
if [[ "$PREVIOUS_PRO" -eq 1 ]]; then
  PREVIOUS_PRO_WHEEL="$(ls "$INSTALL_ROOT"/bundle/wheels/flockspro-*.whl 2>/dev/null | sort -V | tail -n 1 || true)"
  log "这台机器装着老企业版（Python 版），升级后照旧保留"
fi

if [[ "$DRY_RUN" == "1" ]]; then
  log "dry-run: 将安装到 ${INSTALL_ROOT}，基目录 ${BASE:-（默认布局）}，服务用户 ${SERVICE_USER}，数据目录 ${DATA_ROOT}，配置 ${ENV_FILE}，日志 ${LOG_FILE}，端口 ${PORT}，systemd=${HAVE_SYSTEMD}，relocate=${RELOCATE}，迁移旧数据=${MIGRATE_FROM:-无}，保留老企业版=$([[ "$PREVIOUS_PRO" -eq 1 ]] && echo "是（原来的 Python 环境里的${PREVIOUS_PRO_WHEEL:+，没有就用 ${PREVIOUS_PRO_WHEEL}}）" || echo 否)"
  if [[ -n "$BASE" && ! -d "$BASE" ]]; then
    log "dry-run: 基目录 ${BASE} 还不存在，正式安装前要先建好（或挂载好）"
  fi
  exit 0
fi

# ---------------------------------------------------------------------------
# another install root than the build root: rewrite the venv before anything is stopped
# ---------------------------------------------------------------------------
# (the staging copy only; a failure here leaves the running instance alone)
if [[ "$RELOCATE" -eq 1 ]]; then
  relocate_out="$("$BUNDLED_PY" "$SRC_ROOT/installer/relocate.py" apply "$SRC_ROOT" "$SRC_ROOT/installer/relocate.list" "$BUILD_ROOT" "$INSTALL_ROOT" 2>&1)" \
    || fail "Python 环境的路径没能改到 ${INSTALL_ROOT}，运行中的实例未动: ${relocate_out}"
  log "${relocate_out}"
fi

# ---------------------------------------------------------------------------
# service user and directories
# ---------------------------------------------------------------------------
if ! getent passwd "$SERVICE_USER" >/dev/null; then
  # useradd only creates the last path component of the home directory
  mkdir -p "$(dirname "$DATA_HOME")"
  useradd --system --create-home --home-dir "$DATA_HOME" --shell /bin/bash "$SERVICE_USER"
  log "已创建服务用户 ${SERVICE_USER}（HOME=${DATA_HOME}）"
elif [[ "$(getent passwd "$SERVICE_USER" | cut -d: -f6)" != "$DATA_HOME" ]]; then
  log "服务用户 ${SERVICE_USER} 已存在，系统里登记的 HOME 不是 ${DATA_HOME}；服务按 ${ENV_FILE} 里的 HOME=${DATA_HOME} 运行，不受影响"
fi
mkdir -p "$DATA_HOME"
# first thing that changes the machine: a failed copy leaves the previous installation as it was
if [[ -n "$MIGRATE_FROM" ]]; then
  log "拷贝旧数据 ${MIGRATE_FROM} → ${DATA_ROOT}"
  MIGRATE_OUT=""
  # --owner: the copy is handed to the service user before the rename that puts it in place, so an
  # interrupted run leaves either the untouched target (a re-run migrates again) or a complete,
  # service-owned data dir; the data of an existing installation is never re-owned
  if ! MIGRATE_OUT="$("$BUNDLED_PY" "$MIGRATE_HELPER" copy --source "$MIGRATE_FROM" --target "$DATA_ROOT" --stamp "$STAMP" --owner "$SERVICE_USER")"; then
    fail "$MIGRATE_OUT"
  fi
  while IFS= read -r line; do
    if [[ -n "$line" ]]; then
      log "$line"
    fi
  done <<< "$MIGRATE_OUT"
fi
mkdir -p "$DATA_ROOT/config" "$DATA_ROOT/run" "$DATA_ROOT/logs" "$INSTALL_ROOT" "$(dirname "$ENV_FILE")"
chmod 755 "$(dirname "$ENV_FILE")" "$INSTALL_ROOT"
chown "$SERVICE_USER:$SERVICE_USER" "$DATA_HOME" "$DATA_ROOT" "$DATA_ROOT/config" "$DATA_ROOT/run" "$DATA_ROOT/logs"
chmod 750 "$DATA_HOME"
if [[ -n "$BASE" ]]; then
  # makeself created <base>/flocks with umask 077 on the way to the staging dir; the service user
  # has to get through it to app/ and data/
  mkdir -p "$(dirname "$LOG_FILE")"
  chmod 755 "$BASE/flocks"
fi

# ---------------------------------------------------------------------------
# stop and park an existing installation
# ---------------------------------------------------------------------------
run_as_service_user() {
  # $0 is the env file, the remaining arguments are the command to run; start from the
  # repo dir because the installer's own cwd (the staging dir) is not readable by the service user
  runuser -u "$SERVICE_USER" -- bash -c 'unset FLOCKS_DB_BACKEND FLOCKS_DB_DSN FLOCKS_DB_DSN_FILE; set -a; if [ -f "$0" ]; then . "$0" || exit 97; fi; set +a; cd "${FLOCKS_REPO_ROOT:-/}" 2>/dev/null || cd /; exec "$@"' "$ENV_FILE" "$@"
}

if [[ "$EXISTING_INSTALL" -eq 1 ]]; then
  if [[ "$HAVE_SYSTEMD" -eq 1 ]] && systemctl list-unit-files flocks.service >/dev/null 2>&1 && systemctl is-active --quiet flocks; then
    log "停止 flocks 服务"
    systemctl stop flocks || true
  elif [[ -x "$FLOCKS_CLI" ]]; then
    log "停止正在运行的 Flocks"
    run_as_service_user "$FLOCKS_CLI" stop >/dev/null 2>&1 || true
  fi
fi
# park whatever is already there (a previous version or the leftovers of an aborted run)
PARKED=0
for dir in flocks tools bundle cache installer sandbox; do
  if [[ -e "$INSTALL_ROOT/$dir" ]]; then
    mv "$INSTALL_ROOT/$dir" "$INSTALL_ROOT/$dir.bak-$STAMP"
    PARKED=1
  fi
done
if [[ -f "$INSTALL_ROOT/versions.json" ]]; then
  mv "$INSTALL_ROOT/versions.json" "$INSTALL_ROOT/versions.json.bak-$STAMP"
  PARKED=1
fi
if [[ "$PARKED" -eq 1 ]]; then
  log "旧程序目录已改名为 *.bak-${STAMP}（确认新版本正常后可自行清理）"
fi

# ---------------------------------------------------------------------------
# place the payload
# ---------------------------------------------------------------------------
for dir in tools flocks cache sandbox; do
  if [[ -d "$SRC_ROOT/$dir" ]]; then
    mv "$SRC_ROOT/$dir" "$INSTALL_ROOT/$dir"
  fi
done
# installer/ (this script's directory) is moved into place last, see finish_staging
mv "$SRC_ROOT/versions.json" "$INSTALL_ROOT/versions.json"
# this package has no bundle/; the one an earlier package carried the enterprise package in goes back
if [[ "$PREVIOUS_PRO" -eq 1 && -d "$INSTALL_ROOT/bundle.bak-$STAMP" && ! -e "$INSTALL_ROOT/bundle" ]]; then
  mv "$INSTALL_ROOT/bundle.bak-$STAMP" "$INSTALL_ROOT/bundle"
fi
# the payload now lives under the install root; use the python from its final location
BUNDLED_PY="$INSTALL_ROOT/tools/python/bin/python3"
[[ -x "$FLOCKS_CLI" ]] || fail "安装包不完整：缺少 ${FLOCKS_CLI}"
mkdir -p "$INSTALL_ROOT/cache/uv"
chown -R "$SERVICE_USER:$SERVICE_USER" "$REPO_DIR" "$INSTALL_ROOT/cache"
chmod 755 "$INSTALL_ROOT"
selinux_label_base() {
  # SELinux knows no file contexts below a directory like /data: everything there is default_t,
  # which systemd may not be allowed to execute or read. Register each part as equivalent to the
  # directory it stands in for, so it is labelled exactly like the default layout.
  local pairs pair path equiv listed failed=0
  pairs="$INSTALL_ROOT=/opt $DATA_HOME=/var/lib $(dirname "$ENV_FILE")=/etc $(dirname "$LOG_FILE")=/var/log"
  if command -v semanage >/dev/null 2>&1; then
    listed="$(semanage fcontext -l -C 2>/dev/null || true)"
    for pair in $pairs; do
      path="${pair%=*}"
      equiv="${pair#*=}"
      if ! grep -qxF "$path = $equiv" <<<"$listed"; then
        semanage fcontext -a -e "$equiv" "$path" >/dev/null 2>&1 \
          || semanage fcontext -m -e "$equiv" "$path" >/dev/null 2>&1 || failed=1
      fi
    done
    restorecon -R "$BASE/flocks" >/dev/null 2>&1 || failed=1
    if [[ "$failed" -eq 1 ]]; then
      log "警告: SELinux 规则没有全部登记上（semanage fcontext -l -C 可查）；服务起不来时看 ausearch -m avc -ts recent"
    else
      log "SELinux：${BASE}/flocks 下的 app、data、etc、logs 已按 /opt、/var/lib、/etc、/var/log 登记标签"
    fi
  else
    # no semanage (policycoreutils-python-utils): label directly; a full relabel would undo this
    for pair in $pairs; do
      chcon -R --reference="${pair#*=}" "${pair%=*}" >/dev/null 2>&1 || failed=1
    done
    find "$INSTALL_ROOT" -type d -name bin -prune -exec chcon -R --reference=/usr/bin {} + >/dev/null 2>&1 || failed=1
    log "警告: 没有 semanage 命令（policycoreutils-python-utils 包），SELinux 标签是用 chcon 直接打的，整机重打标签（restorecon -R / 或 /.autorelabel）后会丢；装上这个包后再运行一次安装包，就会登记成永久规则"
    if [[ "$failed" -eq 1 ]]; then
      log "警告: 部分 chcon 没成功；服务起不来时看 ausearch -m avc -ts recent"
    fi
  fi
}
# files extracted under /tmp keep tmp_t labels after mv; put the default contexts back
if [[ -n "$BASE" ]] && command -v selinuxenabled >/dev/null 2>&1 && selinuxenabled; then
  selinux_label_base
elif command -v restorecon >/dev/null 2>&1; then
  restorecon -R "$INSTALL_ROOT" "$DATA_HOME" 2>/dev/null || true
fi

# ---------------------------------------------------------------------------
# /etc/flocks/flocks.env  (managed keys are overwritten, everything else kept)
# ---------------------------------------------------------------------------
# offline pins older packages wrote; none may stay: UV_OFFLINE / npm_config_offline break the online
# dependency sync, the offline channel names a release that is not there, and FLOCKS_OFFLINE_INSTALL=1
# turns the updater's refusal back on as soon as FLOCKS_DEPLOY_MODE goes missing from the file
OFFLINE_ONLY_KEYS_RE='^(FLOCKS_OFFLINE_INSTALL|FLOCKS_UPDATE_CHANNEL|UV_OFFLINE|npm_config_offline)='
render_env_template() {
  sed \
    -e "s|@INSTALL_ROOT@|$INSTALL_ROOT|g" \
    -e "s|@DATA_HOME@|$DATA_HOME|g" \
    -e "s|@PORT@|$PORT|g" \
    "$SRC_ROOT/installer/flocks.env.template"
}
# FLOCKS_DEPLOY_MODE is managed so that an install an older offline package left switches over
MANAGED_KEYS="FLOCKS_INSTALL_ROOT FLOCKS_REPO_ROOT FLOCKS_NODE_HOME FLOCKS_DEPLOY_MODE UV_CACHE_DIR UV_PYTHON PATH"
if [[ -n "$PORT_OVERRIDE" ]]; then
  # only an explicit request changes the port of an existing install
  MANAGED_KEYS="$MANAGED_KEYS FLOCKS_PORT"
fi
if [[ -f "$ENV_FILE" ]]; then
  cp "$ENV_FILE" "$ENV_FILE.bak-$STAMP"
  render_env_template > "$ENV_FILE.new"
  "$BUNDLED_PY" - "$ENV_FILE" "$ENV_FILE.new" "$MANAGED_KEYS" <<'PY'
import sys
existing_path, rendered_path, managed = sys.argv[1], sys.argv[2], set(sys.argv[3].split())
def parse(path):
    order, values = [], {}
    for raw in open(path, encoding="utf-8"):
        line = raw.rstrip("\n")
        if not line or line.lstrip().startswith("#") or "=" not in line:
            order.append((None, line)); continue
        key, value = line.split("=", 1)
        order.append((key.strip(), value)); values[key.strip()] = value
    return order, values
old_order, old_values = parse(existing_path)
new_order, new_values = parse(rendered_path)
out = []
for key, value in old_order:
    if key is None:
        out.append(value)
    elif key in managed and key in new_values:
        out.append(f"{key}={new_values[key]}")
    else:
        out.append(f"{key}={value}")
for key, value in new_order:
    if key is not None and key not in old_values:
        out.append(f"{key}={value}")
open(existing_path, "w", encoding="utf-8").write("\n".join(out) + "\n")
PY
  rm -f "$ENV_FILE.new"
  log "已更新 ${ENV_FILE}（保留自定义项，原文件备份为 ${ENV_FILE}.bak-${STAMP}）"
else
  render_env_template > "$ENV_FILE"
  log "已写入 ${ENV_FILE}"
fi
# drop the offline pins an older package left in this file, otherwise the updater keeps refusing
# online upgrades and uv / npm stay offline
sed -i -E "/$OFFLINE_ONLY_KEYS_RE/d" "$ENV_FILE"
log "升级方式：在线（和源码安装一样），或者用新版安装包覆盖"
chmod 640 "$ENV_FILE"
chown "root:$SERVICE_USER" "$ENV_FILE"

PROFILE="$DATA_ROOT/config/install_profile.json"
if [[ ! -f "$PROFILE" ]]; then
  printf '{\n  "Language": "zh-CN"\n}\n' > "$PROFILE"
  chown "$SERVICE_USER:$SERVICE_USER" "$PROFILE"
fi

if [[ "$RELOCATE" -eq 1 ]]; then
  # the rewritten venv has to work from its new place, run the way the service runs it, before anything
  # is started on it (-I: not from the current directory, only through the venv's editable install)
  module_file="$(run_as_service_user "$VENV_BIN/python" -I -c 'import flocks; print(flocks.__file__)' 2>/dev/null || true)"
  if [[ "$module_file" != "$REPO_DIR/flocks/"* ]] || ! run_as_service_user "$FLOCKS_CLI" --version >/dev/null 2>&1; then
    fail "改到 ${INSTALL_ROOT} 的 Python 环境不能用（import flocks: ${module_file:-报错}）"
  fi
  log "Python 环境已改到 ${INSTALL_ROOT}（import flocks、flocks --version 正常）"
fi

# ---------------------------------------------------------------------------
# the Python enterprise package of before, carried into the new venv
# ---------------------------------------------------------------------------
# As it was installed in the venv just parked, else from the bundle's wheel (without its
# dependencies, which this venv has). It is put together in a directory of its own first and goes
# into the venv only once the new program's own plugin loader, run on it the way the service runs it
# at start, loads and calls every entry point it declares without a failure: a critical one that
# fails closes the whole service, an ordinary one that fails leaves its features broken. A package
# that does not pass, or a step that fails on the way, leaves nothing behind in the venv.
# 0: kept; 1: not kept, PREVIOUS_PRO_PROBLEM says why.
PREVIOUS_PRO_PROBLEM=""
PREVIOUS_PRO_CHECK='
import importlib.metadata as m, os, sys
staging = sys.argv[1]
sys.path.insert(0, staging)
dists = [d for d in m.distributions(path=[staging]) if (d.metadata["Name"] or "").lower() == "flockspro"]
if not dists:
    print("no flockspro distribution", file=sys.stderr); sys.stdout.flush(); os._exit(1)
names = {ep.name for ep in dists[0].entry_points if ep.group in ("flocks.plugins", "flocks.plugins.critical")}
from flocks.plugin.loader import PluginLoader
result = PluginLoader._load_entry_points()
failed = sorted({n for n in result.critical_entrypoint_failures if n in names}
                | {e for e in PluginLoader._last_load_errors if any(e.startswith(f"entry point {n}:") for n in names)})
if failed:
    print("; ".join(failed)[:300], file=sys.stderr)
sys.stderr.flush()
# its bootstrap may leave threads running: the answer is in, end here
os._exit(1 if failed else 0)
'
keep_previous_enterprise_package() {
  local wheel="$1" old_venv="$2" new_venv="$3" old_site new_site staging entry name check_out moved=""
  new_site="$(ls -d "$new_venv"/lib/python3.*/site-packages 2>/dev/null | head -n 1 || true)"
  old_site="$(ls -d "$old_venv"/lib/python3.*/site-packages 2>/dev/null | head -n 1 || true)"
  if [[ -z "$new_site" ]]; then
    PREVIOUS_PRO_PROBLEM="新的 Python 环境里没有 site-packages（${new_venv}）"
    return 1
  fi
  # (inside the if that calls this, a failing command does not stop the installer: each step is checked)
  staging="$(mktemp -d "$INSTALL_ROOT/cache/previous-enterprise.XXXXXX" 2>/dev/null || true)"
  if [[ -z "$staging" || ! -d "$staging" ]]; then
    PREVIOUS_PRO_PROBLEM="在 ${INSTALL_ROOT}/cache 下建不了临时目录"
    return 1
  fi
  if [[ -n "$old_site" && -d "$old_site/flockspro" ]]; then
    # the package, its metadata (entry points) and the code-audit engine it may have brought
    for entry in "$old_site"/flockspro "$old_site"/flockspro-*.dist-info "$old_site"/flocks_code_security* "$old_site"/flocks_code_security-*.dist-info; do
      [[ -e "$entry" && ! -e "$staging/${entry##*/}" ]] || continue
      if ! cp -a "$entry" "$staging/"; then
        PREVIOUS_PRO_PROBLEM="拷不出 ${entry}"
        break
      fi
    done
    if [[ -z "$PREVIOUS_PRO_PROBLEM" ]] && ! chown -R "$SERVICE_USER:$SERVICE_USER" "$staging"; then
      PREVIOUS_PRO_PROBLEM="改不了 ${staging} 的属主"
    fi
  elif [[ -n "$wheel" && -f "$wheel" ]]; then
    if ! chown -R "$SERVICE_USER:$SERVICE_USER" "$staging"; then
      PREVIOUS_PRO_PROBLEM="改不了 ${staging} 的属主"
    elif ! run_as_service_user "$UV_BIN" pip install --offline --python "$new_venv/bin/python" --no-deps --target "$staging" "$wheel" >/dev/null 2>&1; then
      PREVIOUS_PRO_PROBLEM="${wheel##*/} 装不进新的 Python 环境"
    fi
  else
    PREVIOUS_PRO_PROBLEM="原来的 Python 环境里找不到它（${old_site:-$old_venv}），也没有老离线包带的 wheel"
  fi
  if [[ -z "$PREVIOUS_PRO_PROBLEM" ]]; then
    for entry in "$staging"/*; do
      name="${entry##*/}"
      [[ "$name" != bin ]] || continue
      if [[ -e "$new_site/$name" ]]; then
        PREVIOUS_PRO_PROBLEM="新的 Python 环境里已经有 ${name}"
        break
      fi
    done
  fi
  if [[ -z "$PREVIOUS_PRO_PROBLEM" ]]; then
    if ! check_out="$(run_as_service_user $(command -v timeout >/dev/null 2>&1 && echo timeout 300) "$new_venv/bin/python" -I -c "$PREVIOUS_PRO_CHECK" "$staging" 2>&1 >/dev/null)"; then
      PREVIOUS_PRO_PROBLEM="它在新版开源上加载不起来（老企业版包和这一版不配${check_out:+：$(printf '%s' "$check_out" | tail -n 1)}）"
    fi
  fi
  if [[ -z "$PREVIOUS_PRO_PROBLEM" ]]; then
    for entry in "$staging"/*; do
      name="${entry##*/}"
      [[ "$name" != bin ]] || continue
      if mv "$entry" "$new_site/"; then
        moved="$moved $name"
      else
        PREVIOUS_PRO_PROBLEM="${name} 移不进新的 Python 环境"
        break
      fi
    done
    if [[ -n "$PREVIOUS_PRO_PROBLEM" ]]; then
      # half a package (its dist-info without its code, say) is worse than none: what went in comes out
      for name in $moved; do
        mv "$new_site/$name" "$staging/" || PREVIOUS_PRO_PROBLEM="${PREVIOUS_PRO_PROBLEM}；${new_site}/${name} 没能撤回，请手工移走"
      done
    fi
  fi
  # what is left in the staging directory goes, file by file (nothing else is in it)
  find "$staging" ! -type d -exec rm -f {} + 2>/dev/null || true
  find "$staging" -depth -type d -exec rmdir {} + 2>/dev/null || true
  [[ -z "$PREVIOUS_PRO_PROBLEM" ]]
}
PREVIOUS_PRO_KEPT=0
if [[ "$PREVIOUS_PRO" -eq 1 ]]; then
  if keep_previous_enterprise_package "$PREVIOUS_PRO_WHEEL" "$INSTALL_ROOT/flocks.bak-$STAMP/.venv" "$REPO_DIR/.venv"; then
    PREVIOUS_PRO_KEPT=1
    log "老企业版（Python 版）已装进新的 Python 环境"
  else
    log "警告: 老企业版没能保留：${PREVIOUS_PRO_PROBLEM}；这台机器先按开源版运行（老企业版的功能和安全配置都不在了），授权文件还在，升级到新企业版时照样沿用"
  fi
fi

# ---------------------------------------------------------------------------
# CLI wrapper
# ---------------------------------------------------------------------------
sed -e "s|@ENV_FILE@|$ENV_FILE|g" -e "s|@FLOCKS_CLI@|$FLOCKS_CLI|g" -e "s|@SERVICE_USER@|$SERVICE_USER|g" \
  "$SRC_ROOT/installer/flocks-cli-wrapper.sh" > "$WRAPPER"
chmod 755 "$WRAPPER"

# the code on disk is now CORE_VERSION. The updater's version marker can still name a newer version (a
# downgrade, or a hand-made rollback before a repair run); get_current_version() reports the higher of
# marker and pyproject, so the WebUI would show a version that is not installed.
VERSION_MARKER="$DATA_ROOT/version/.current_version"
if [[ -f "$VERSION_MARKER" ]] && version_older "$CORE_VERSION" "$(tr -d '[:space:]' < "$VERSION_MARKER")"; then
  printf '%s\n' "${CORE_VERSION#v}" > "$VERSION_MARKER"
  log "版本标记 ${VERSION_MARKER} 已改回 ${CORE_VERSION#v}"
fi
# the updater's last upgrade record describes code this package has just replaced: keep it for diagnosis
# but out of the way, so it can never let a later package through the downgrade guard again
UPGRADE_RESULT="$DATA_ROOT/run/upgrade-result.json"
if [[ -f "$UPGRADE_RESULT" ]]; then
  mv "$UPGRADE_RESULT" "$UPGRADE_RESULT.bak-$STAMP"
  log "上次在线升级的记录已改名为 ${UPGRADE_RESULT}.bak-${STAMP}"
fi

# ---------------------------------------------------------------------------
# systemd, firewall, time sync
# ---------------------------------------------------------------------------
if [[ "$HAVE_SYSTEMD" -eq 1 ]]; then
  sed -e "s|@INSTALL_ROOT@|$INSTALL_ROOT|g" -e "s|@ENV_FILE@|$ENV_FILE|g" -e "s|@SERVICE_USER@|$SERVICE_USER|g" \
    "$SRC_ROOT/installer/flocks.service" > "$UNIT_FILE"
  systemctl daemon-reload
  systemctl enable flocks >/dev/null 2>&1 || true
  if systemctl list-unit-files chronyd.service >/dev/null 2>&1; then
    systemctl enable --now chronyd >/dev/null 2>&1 || true
  fi
fi

open_firewall_port() {
  # firewalld: the port must be in the permanent *and* the runtime config of every zone that
  # is bound to an interface or source (plus the default zone). A rule someone added earlier
  # with a plain `--add-port` lives in runtime only and is gone after reload / reboot, so the
  # runtime query alone must never decide to skip the permanent rule.
  local port="$1" zone zones changed=0
  # every query is `|| true`: under set -e a failing firewall-cmd inside the substitution would
  # abort the whole installer at this point, after the files have already been replaced
  zones="$( { firewall-cmd --get-default-zone 2>/dev/null || true; firewall-cmd --get-active-zones 2>/dev/null | awk '/^[^[:space:]]/ {print $1}' || true; } | sort -u | tr '\n' ' ' || true)"
  if [[ -z "${zones// /}" ]]; then
    # zone queries failed although firewalld answered --state: fall back to firewalld's default zone
    zones="public"
  fi
  # writes are best effort too: the program files are already in place, a firewalld refusal
  # must be reported, not turn into an aborted install with the service left stopped
  local failed=0
  for zone in $zones; do
    if ! firewall-cmd --permanent --zone="$zone" --query-port="${port}/tcp" >/dev/null 2>&1; then
      if firewall-cmd --permanent --zone="$zone" --add-port="${port}/tcp" >/dev/null 2>&1; then changed=1; else failed=1; fi
    fi
  done
  if [[ "$changed" -eq 1 ]]; then
    firewall-cmd --reload >/dev/null 2>&1 || failed=1
  fi
  for zone in $zones; do
    if ! firewall-cmd --zone="$zone" --query-port="${port}/tcp" >/dev/null 2>&1; then
      if firewall-cmd --zone="$zone" --add-port="${port}/tcp" >/dev/null 2>&1; then changed=1; else failed=1; fi
    fi
  done
  if [[ "$failed" -eq 1 ]]; then
    log "警告: firewalld 未能放行 ${port}/tcp（zone: ${zones}），请手动执行 firewall-cmd --permanent --add-port=${port}/tcp && firewall-cmd --reload"
  elif [[ "$changed" -eq 1 ]]; then
    log "已在 firewalld 放行 ${port}/tcp（zone: ${zones}）"
  fi
}
if [[ "${FLOCKS_OFFLINE_SKIP_FIREWALL:-0}" != "1" ]] && command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  open_firewall_port "$PORT"
fi

# ---------------------------------------------------------------------------
# start and verify
# ---------------------------------------------------------------------------
finish_staging() {
  # the payload has been moved out; keep the installer files next to the install and
  # drop the now-empty staging directory (rmdir refuses anything that is not empty)
  if [[ -d "$SRC_ROOT/installer" && ! -e "$INSTALL_ROOT/installer" ]]; then
    mv "$SRC_ROOT/installer" "$INSTALL_ROOT/installer"
  fi
  # leftovers parked by an earlier failed run go next to the *.bak-* dirs, out of the way
  local leftover
  for leftover in "$SRC_ROOT/$FAILED_DIR_PREFIX"*; do
    [[ -d "$leftover" ]] || continue
    mv "$leftover" "$INSTALL_ROOT/" 2>/dev/null || true
  done
  rmdir "$SRC_ROOT" 2>/dev/null || true
  # installed elsewhere from the default extraction dir (a base install re-run without
  # FLOCKS_OFFLINE_BASE): makeself created the build root only to hold .staging
  if [[ "$RELOCATE" -eq 1 && "$SRC_ROOT" == "$BUILD_ROOT/.staging" ]]; then
    rmdir "$BUILD_ROOT" 2>/dev/null || true
  fi
}
report_migration() {
  if [[ -n "$MIGRATE_FROM" ]]; then
    log "旧数据目录 ${MIGRATE_FROM} 原样保留；确认新实例里的账号、会话和配置都在之后可自行清理"
  fi
  if [[ "$PREVIOUS_PRO" -eq 1 ]]; then
    log "企业版换成了单独的安装包，老企业版不再更新；升级到新企业版：以 root 执行 bash flockspro-<版本>-<平台>.run（数据和授权沿用），或在网页左下角的账号菜单 → Flocks Pro 里升级"
  fi
}

# ---------------------------------------------------------------------------
# sandbox mode: Docker and the sandbox image the package carries
# ---------------------------------------------------------------------------
# Before the service starts, so the service user is in the docker group from its first start.
# Sandbox mode is off until an administrator turns it on, and what it needs is not this
# install's to decide: it is done only when asked for, and a failure does not fail the install.
SANDBOX_INSTALLER="$INSTALL_ROOT/sandbox/install-docker.sh"
SANDBOX_HELPER="$INSTALL_ROOT/sandbox/setup-helper.sh"
SANDBOX_HELPER_STATE="${FLOCKS_SANDBOX_SETUP_DIR:-/var/lib/flocks-sandbox-setup}"   # where setup-helper.sh keeps "off"
SANDBOX_NOTE=""
SANDBOX_BUTTON=0

# $1 and every directory above it: root's, and no one else may write there.
sandbox_way_is_roots() {
  local way="$1" found
  while :; do
    # A look that fails has not shown the place to be root's.
    found="$(find "$way" -prune \( ! -user root -o \( ! -type l \( -perm -020 -o -perm -002 \) \) \) -print 2>/dev/null)" || return 1
    [[ -z "$found" ]] || return 1
    [[ "$way" != / ]] || return 0
    way="$(dirname "$way")"
  done
}
# What root runs from sandbox/, and what an administrator is told to run with sudo, has to be root's
# alone: the directory, everything in it and every directory above it. An install under a base
# directory another account can write (FLOCKS_OFFLINE_BASE on a shared disk) is not. There this
# install runs nothing of sandbox/, leaves no helper, and names no command into it.
sandbox_dir_is_roots() {
  local dir="$INSTALL_ROOT/sandbox" real found
  found="$(find "$dir" \( ! -user root -o \( ! -type l \( -perm -020 -o -perm -002 \) \) \) -print 2>/dev/null)" || return 1
  [[ -z "$found" ]] || return 1
  sandbox_way_is_roots "$(dirname "$dir")" || return 1
  # Reached through a link (a base directory that is one), the place it leads to counts as well.
  real="$(cd "$dir" 2>/dev/null && pwd -P)" || return 1
  [[ "$real" == "$dir" ]] || sandbox_way_is_roots "$real"
}
SANDBOX_TRUSTED=0
if [[ -f "$SANDBOX_INSTALLER" ]]; then
  if sandbox_dir_is_roots; then
    SANDBOX_TRUSTED=1
  else
    # A helper an earlier install left for this place is not to go on listening.
    [[ "$HAVE_SYSTEMD" -ne 1 ]] || systemctl disable --now flocks-sandbox-setup.socket >/dev/null 2>&1 || true
    # "No button" said here cannot be recorded by the helper's own disable (nothing of sandbox/ is
    # run). It is kept where the helper looks for it, in root's own directory: an upgrade after this
    # place has been made root's alone then leaves the helper off.
    if [[ "$HAVE_SYSTEMD" -eq 1 && "${FLOCKS_OFFLINE_SANDBOX_BUTTON:-}" == "0" ]]; then
      if mkdir -p "$SANDBOX_HELPER_STATE" && printf 'off\n' >"$SANDBOX_HELPER_STATE/mode"; then
        log "没有启用设置页的一键安装 Docker（FLOCKS_OFFLINE_SANDBOX_BUTTON=0），已记下，以后升级也保持停用"
      else
        log "没能记下「不启用设置页的一键安装 Docker」（${SANDBOX_HELPER_STATE}/mode 写不进去）：以后升级时请再带上 FLOCKS_OFFLINE_SANDBOX_BUTTON=0"
      fi
    fi
    SANDBOX_NOTE="沙箱模式要用的 Docker 这次没有准备，网页上也不会给安装命令：${INSTALL_ROOT} 或它的上级目录不归 root 独占，root 不该执行其中的脚本。要用沙箱模式，请管理员把安装包解到只有 root 能写的目录（bash flocks-offline.run --noexec --target /root/flocks-offline），执行其中的 sandbox/install-docker.sh --user ${SERVICE_USER}"
  fi
fi
# The settings page's one-click install: the service account asks, root's helper installs. Left on
# unless the administrator says no; a machine without systemd has no such helper.
if [[ "$SANDBOX_TRUSTED" -eq 1 && -f "$SANDBOX_HELPER" && "$HAVE_SYSTEMD" -eq 1 ]]; then
  if [[ "${FLOCKS_OFFLINE_SANDBOX_BUTTON:-}" == "0" ]]; then
    sh "$SANDBOX_HELPER" disable >/dev/null 2>&1 || true
    log "没有启用设置页的一键安装 Docker（FLOCKS_OFFLINE_SANDBOX_BUTTON=0）"
  else
    SANDBOX_HELPER_RC=0
    sh "$SANDBOX_HELPER" install --user "$SERVICE_USER" --restart flocks.service >>"$LOG_FILE" 2>&1 || SANDBOX_HELPER_RC=$?
    # 3: an administrator turned it off before (setup-helper.sh disable). That holds across upgrades,
    # unless this install says yes in so many words.
    if [[ "$SANDBOX_HELPER_RC" -eq 3 && "${FLOCKS_OFFLINE_SANDBOX_BUTTON:-}" == "1" ]]; then
      SANDBOX_HELPER_RC=0
      sh "$SANDBOX_HELPER" enable >>"$LOG_FILE" 2>&1 || SANDBOX_HELPER_RC=$?
    fi
    case "$SANDBOX_HELPER_RC" in
      0)
        SANDBOX_BUTTON=1
        log "设置页可以一键安装沙箱模式要用的 Docker（由 root 的助手 flocks-sandbox-setup 执行；不想要：sudo sh ${SANDBOX_HELPER} disable）"
        ;;
      3) log "设置页的一键安装 Docker 之前被管理员停用，保持停用（要启用：sudo sh ${SANDBOX_HELPER} enable）" ;;
      # 4: the install lies where another account could change what root would run.
      4) log "没有启用设置页的一键安装 Docker：安装目录或它的上级目录不归 root 独占（详见 ${LOG_FILE}）" ;;
      *) log "设置页的一键安装 Docker 没有装好（原因见 ${LOG_FILE}），不影响其它功能" ;;
    esac
  fi
fi
if [[ "$SANDBOX_TRUSTED" -eq 1 ]]; then
  if [[ "${FLOCKS_OFFLINE_SANDBOX:-0}" == "1" ]]; then
    log "准备沙箱模式要用的 Docker 和镜像（FLOCKS_OFFLINE_SANDBOX=1）"
    if sh "$SANDBOX_INSTALLER" --user "$SERVICE_USER" 2>&1 | tee -a "$LOG_FILE"; then
      SANDBOX_NOTE="沙箱模式可以用了：在网页的「设置 → 偏好设置 → 使用沙箱模式执行」打开"
    else
      SANDBOX_NOTE="沙箱模式要用的 Docker 没有准备好（原因见上面），不影响其它功能；处理后执行 sudo sh ${SANDBOX_INSTALLER} --user ${SERVICE_USER}"
    fi
  elif ! sh "$SANDBOX_INSTALLER" --check >/dev/null 2>&1; then
    SANDBOX_NOTE="要用沙箱模式（智能体的命令在 Docker 容器里执行）：安装包自带 Docker 和镜像，执行 sudo sh ${SANDBOX_INSTALLER} --user ${SERVICE_USER} 装好，再重启服务"
    if [[ "$SANDBOX_BUTTON" -eq 1 ]]; then
      SANDBOX_NOTE="要用沙箱模式（智能体的命令在 Docker 容器里执行）：安装包自带 Docker 和镜像，到网页的「设置 → 偏好设置 → 使用沙箱模式执行」点「一键安装」；也可以执行 sudo sh ${SANDBOX_INSTALLER} --user ${SERVICE_USER} 再重启服务"
    fi
  fi
fi

if [[ "${FLOCKS_OFFLINE_SKIP_START:-0}" == "1" ]]; then
  finish_staging
  log "已安装，未启动服务（FLOCKS_OFFLINE_SKIP_START=1）"
  [[ -z "$SANDBOX_NOTE" ]] || log "$SANDBOX_NOTE"
  report_migration
  exit 0
fi

if [[ "$HAVE_SYSTEMD" -eq 1 ]]; then
  log "启动 flocks 服务"
  systemctl restart flocks || fail "flocks 服务启动失败，请查看: journalctl -u flocks -n 100 --no-pager"
else
  log "没有 systemd，直接以 ${SERVICE_USER} 用户启动"
  run_as_service_user "$FLOCKS_CLI" start --no-browser --skip-webui-build >/dev/null || fail "flocks start 失败，请查看 ${DATA_ROOT}/logs/backend.log"
fi

health_ok() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 3 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1
  else
    "$BUNDLED_PY" - "$PORT" <<'PY'
import sys, urllib.request
try:
    urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/api/health", timeout=3)
except Exception:
    sys.exit(1)
PY
  fi
}
waited=0
until health_ok; do
  if (( waited >= HEALTH_TIMEOUT )); then
    tail -n 50 "$DATA_ROOT/logs/backend.log" 2>/dev/null || true
    fail "服务在 ${HEALTH_TIMEOUT} 秒内没有就绪，请查看 ${DATA_ROOT}/logs/backend.log"
  fi
  sleep 3
  waited=$((waited + 3))
done

SERVER_IP="$( (ip -4 route get 1.1.1.1 2>/dev/null || true) | awk '/src/ {for (i=1;i<=NF;i++) if ($i=="src") print $(i+1)}' | head -n 1 || true)"
[[ -n "$SERVER_IP" ]] || SERVER_IP="$( (hostname -I 2>/dev/null || true) | awk '{print $1}' || true)"
[[ -n "$SERVER_IP" ]] || SERVER_IP="<服务器IP>"
finish_staging
log "安装完成：http://${SERVER_IP}:${PORT}"
[[ -z "$SANDBOX_NOTE" ]] || log "$SANDBOX_NOTE"
report_migration
