#!/bin/sh
#
# One click on the settings page installs the Docker this package carries: the part that is root's.
#
# The service runs as an ordinary account and installing Docker takes root. An install made by root
# leaves a helper behind (`install`): a systemd socket only the service account may connect to, and
# a unit that systemd starts as root for each connection, running this script's `run`. `run` takes
# nothing from the connection: that it was made is the whole request. It runs install-docker.sh, the
# one beside it, for the one account the helper was installed for, and restarts the service when the
# account is in the docker group and the service's processes are not yet (a running process does
# not get a new group).
#
# A socket, not a file to write: a service confined to a read-only view of the machine
# (ProtectSystem=strict) can still connect to it.
#
#   sudo sh setup-helper.sh install --user ACCOUNT [--restart UNIT] [--script PATH]
#   sudo sh setup-helper.sh disable | enable
#        sh setup-helper.sh run --user ACCOUNT [--restart UNIT]      (the unit's own command)
#
#   --user     the account the service runs as (not root: a service run by root installs by itself)
#   --restart  the systemd unit restarted once the account is on Docker and the service is not
#   --script   the path the unit calls this script by (default: where it is now). An install whose
#              tree changes place on upgrade gives the path that stays, e.g. through its `current`
#
# What it means for the machine: with the helper on, that account can have Docker installed and
# itself let onto it whenever it asks, and an account on Docker can act as root on the machine. An
# administrator who does not want that turns it off with `disable` (FLOCKS_OFFLINE_SANDBOX_BUTTON=0
# at install does the same); Docker is then installed by hand, with install-docker.sh. `disable`
# holds: an `install` run again later (an upgrade of the package) leaves the helper off and exits 3,
# until an administrator says `enable`.
#
# It is left only where what root would run is root's alone: this directory, everything in it and
# every directory on the way to it. Elsewhere `install` leaves none and exits 4.
#
# /run/flocks-sandbox-setup.sock   root:<the account's group> 0660; connecting to it asks
# State, all of it root's, in /var/lib/flocks-sandbox-setup:
#   info     who the helper acts for (the service reads it to know the helper is its own)
#   mode     "off" once an administrator disabled it
#   runs     how many times it ran
#   status   {"run","state","exit","restart","at"} of the last run: running, succeeded or failed
#   log      what install-docker.sh said in the last run

set -eu
umask 022
export LC_ALL=C

NAME=flocks-sandbox-setup
STATE=${FLOCKS_SANDBOX_SETUP_DIR:-/var/lib/$NAME}
SOCKET=${FLOCKS_SANDBOX_SETUP_SOCKET:-/run/$NAME.sock}
UNIT_DIR=${FLOCKS_SANDBOX_SETUP_UNIT_DIR:-/etc/systemd/system}
here=$(cd "$(dirname "$0")" && pwd -P)

say() { printf '%s\n' "$*"; }
die() {
	printf '错误：%s\n' "$*" >&2
	exit 1
}

usage() {
	cat <<EOF
用法：sudo sh $0 install --user 账号 [--restart 服务单元] [--script 路径]
      sudo sh $0 disable | enable

install  装上「设置页一键安装 Docker」用的 root 助手：之后运行 Flocks 的账号可以在网页上点一下，
         由 root 执行安装包里的 install-docker.sh（装 Docker、把这个账号加进 docker 组、导入沙箱镜像）。
         docker 组的账号等于能以 root 身份操作这台机器；不想让这个账号自己能做到这一步，就不要装。
disable  停用这个助手，以后再运行安装包也不会自动恢复。Docker 改为手工安装：sudo sh $here/install-docker.sh --user 账号
enable   把停用的助手重新启用。
EOF
}

command=${1:-}
[ "$#" -eq 0 ] || shift
case "$command" in
install | run | disable | enable) ;;
-h | --help | "")
	usage
	exit 0
	;;
*) die "不认识的命令 ${command}（$0 --help 看用法）" ;;
esac

user= restart= script=$here/setup-helper.sh
while [ "$#" -gt 0 ]; do
	case "$1" in
	--user | --restart | --script)
		[ "$#" -ge 2 ] || die "$1 后面要跟一个值"
		case "$1" in
		--user) user=$2 ;;
		--restart) restart=$2 ;;
		--script) script=$2 ;;
		esac
		shift 2
		;;
	-h | --help)
		usage
		exit 0
		;;
	*) die "不认识的参数 $1（$0 --help 看用法）" ;;
	esac
done

# What goes into a unit file or onto a command line as it is.
case "$user" in
*[!A-Za-z0-9._-]* | -*) die "--user 要的是账号名" ;;
esac
case "$restart" in
*[!A-Za-z0-9@._:-]* | -*) die "--restart 要的是 systemd 单元名" ;;
esac
# plain_path NAME VALUE: an absolute path of letters, digits and / . _ -
plain_path() {
	case "$2" in
	/*) ;;
	*) die "$1 要的是绝对路径" ;;
	esac
	case "$2" in
	*[!A-Za-z0-9/._-]*) die "$1 的路径里只能有字母、数字和 / . _ -（现在是 ${2}）" ;;
	esac
}
plain_path FLOCKS_SANDBOX_SETUP_DIR "$STATE"
plain_path FLOCKS_SANDBOX_SETUP_SOCKET "$SOCKET"

have_systemd() {
	[ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1
}

# others_can_change PATH...: prints what, among them and below them, is not root's alone
# (a link's own mode says nothing: who may change it is decided by its directory).
others_can_change() {
	find "$@" \( ! -user root -o \( ! -type l \( -perm -020 -o -perm -002 \) \) \) -print 2>/dev/null | head -n 1
}

# way_is_roots PATH: PATH itself and every directory or link above it, up to /, are root's alone
way_is_roots() {
	way=$1
	while :; do
		[ -z "$(find "$way" -prune \( ! -user root -o \( ! -type l \( -perm -020 -o -perm -002 \) \) \) -print 2>/dev/null)" ] || return 1
		[ "$way" != / ] || return 0
		way=$(dirname "$way")
	done
}

# root_controlled DIR: DIR, everything in it and every directory above it are root's alone, so
# nobody else can change what root is about to run or put something else in its place.
root_controlled() {
	[ -z "$(others_can_change "$1")" ] && way_is_roots "$(dirname "$1")"
}

# leads_here PATH: PATH is this script, by a way on which nothing is another account's to change
# (the path a unit calls it by may go through a link, an install's `current`).
leads_here() {
	[ -f "$1" ] && [ "$(basename "$1")" = setup-helper.sh ] &&
		[ "$(cd "$(dirname "$1")" 2>/dev/null && pwd -P)" = "$here" ] && way_is_roots "$(dirname "$1")"
}

# ---------------------------------------------------------------------------------------------
if [ "$command" = disable ]; then
	[ "$(id -u)" = 0 ] || die "要用 root 运行（命令前面加 sudo）"
	have_systemd || die "这台机器不是 systemd 管的，没有装过这个助手"
	# Kept, so that a later install (an upgrade of the package) does not turn it on again.
	mkdir -p "$STATE"
	printf 'off\n' >"$STATE/mode"
	if ! systemctl disable --now "$NAME.socket" >/dev/null 2>&1 && systemctl is-active --quiet "$NAME.socket"; then
		die "没能停下 $NAME.socket（systemctl status $NAME.socket）。停用已经记下，助手不会再执行安装，但这个单元还在监听"
	fi
	say "已停用设置页的一键安装，以后再运行安装包也不会自动恢复（恢复：sudo sh $here/setup-helper.sh enable）。"
	say "要装 Docker 时执行：sudo sh $here/install-docker.sh --user 账号"
	exit 0
fi

if [ "$command" = enable ]; then
	[ "$(id -u)" = 0 ] || die "要用 root 运行（命令前面加 sudo）"
	have_systemd || die "这台机器不是 systemd 管的，没有这个助手"
	[ -f "$UNIT_DIR/$NAME.socket" ] && [ -f "$UNIT_DIR/$NAME@.service" ] ||
		die "这台机器上没有装过这个助手：重新运行安装包，或执行 sudo sh $here/setup-helper.sh install --user 账号"
	printf 'on\n' >"$STATE/mode"
	systemctl enable "$NAME.socket" >/dev/null 2>&1 || die "没能启用 $NAME.socket：systemctl enable $NAME.socket"
	systemctl restart "$NAME.socket" || die "没能启动 $NAME.socket：systemctl status $NAME.socket"
	say "已启用设置页的一键安装。注意：这等于允许运行 Flocks 的账号自己要到 Docker，而 docker 组的账号等于能以 root 身份操作这台机器。"
	exit 0
fi

[ -n "$user" ] || die "要用 --user 给出运行 Flocks 的账号"

# ---------------------------------------------------------------------------------------------
if [ "$command" = install ]; then
	[ "$(id -u)" = 0 ] || die "要用 root 运行（命令前面加 sudo）"
	# The path goes into the unit as it is.
	plain_path --script "$script"
	have_systemd || die "这台机器不是 systemd 管的，装不了一键安装的助手；要装 Docker 时执行 sudo sh $here/install-docker.sh --user $user"
	[ "$user" != root ] || die "以 root 运行的服务不用这个助手：它自己就能装"
	id "$user" >/dev/null 2>&1 || die "没有账号 $user"
	[ -f "$here/install-docker.sh" ] || die "$here 里没有 install-docker.sh"
	# What systemd is to run as root has to be root's alone before it is registered: by the time
	# `run` looks, root is already running the script.
	if ! root_controlled "$here" || ! leads_here "$script"; then
		systemctl disable --now "$NAME.socket" >/dev/null 2>&1 || true
		say "没有启用设置页的一键安装：$here 里或去往它的路径上，有不归 root 所有、或别的账号能改的东西，root 不该把其中的脚本注册成服务。"
		say "要装 Docker 时，请管理员把安装包解到只有 root 能写的目录，运行那里的 install-docker.sh --user ${user}；不要以 root 运行这个目录里的脚本。"
		exit 4
	fi
	group=$(id -gn "$user")

	mkdir -p "$STATE"
	chown root:root "$STATE"
	chmod 0755 "$STATE"
	printf 'user=%s\nrestart=%s\n' "$user" "$restart" >"$STATE/info"
	chmod 0644 "$STATE/info"
	command -v restorecon >/dev/null 2>&1 && restorecon -R "$STATE" >/dev/null 2>&1 || true

	# One run at a time; the socket's file goes when the unit stops, so that its being there says
	# the helper is listening.
	socket_unit="[Unit]
Description=Flocks sandbox setup: the settings page asks for Docker here

[Socket]
ListenStream=$SOCKET
SocketUser=root
SocketGroup=$group
SocketMode=0660
Accept=yes
MaxConnections=1
RemoveOnStop=yes

[Install]
WantedBy=sockets.target"
	service_unit="[Unit]
Description=Flocks sandbox setup: installs the packaged Docker for $user, asked for on the settings page
CollectMode=inactive-or-failed

[Service]
Type=oneshot
StandardInput=null
Environment=FLOCKS_SANDBOX_SETUP_DIR=$STATE
ExecStart=/bin/sh $script run --user $user${restart:+ --restart $restart}"
	changed=0
	# write_unit NAME TEXT: only when it is not what is there already
	write_unit() {
		[ "$(cat "$UNIT_DIR/$1" 2>/dev/null || true)" != "$2" ] || return 0
		printf '%s\n' "$2" >"$UNIT_DIR/$1"
		chmod 0644 "$UNIT_DIR/$1"
		changed=1
	}
	write_unit "$NAME.socket" "$socket_unit"
	write_unit "$NAME@.service" "$service_unit"
	[ "$changed" = 0 ] || systemctl daemon-reload
	# An administrator turned it off: the units are kept current, and it stays off.
	if [ "$(cat "$STATE/mode" 2>/dev/null || true)" = off ]; then
		say "设置页的一键安装之前被管理员停用了，这次没有重新启用。要启用：sudo sh $here/setup-helper.sh enable"
		exit 3
	fi
	systemctl enable "$NAME.socket" >/dev/null 2>&1 || die "没能启用 $NAME.socket：systemctl enable $NAME.socket"
	# Started again so that a changed unit is the one that listens; starting it asks for nothing.
	systemctl restart "$NAME.socket" || die "没能启动 $NAME.socket：systemctl status $NAME.socket"
	say "设置页的「一键安装」已就绪：账号 ${user} 在网页上点一下，就由 root 安装 Docker、把它加进 docker 组并导入沙箱镜像。"
	say "  注意：docker 组的账号等于能以 root 身份操作这台机器。不想让这个账号自己能做到这一步，执行 sudo sh $here/setup-helper.sh disable"
	exit 0
fi

# ---------------------------------------------------------------------------------------------
# run: what systemd starts when the account connected to the socket.
[ "$(id -u)" = 0 ] || die "run 是给 systemd 的单元用的，要以 root 运行"
[ -d "$STATE" ] || die "没有 ${STATE}：先执行 sudo sh $here/setup-helper.sh install --user $user"
# Turned off by an administrator: nothing is run, even where its unit could not be stopped.
[ "$(cat "$STATE/mode" 2>/dev/null || true)" != off ] || die "设置页的一键安装已被管理员停用（恢复：sudo sh $here/setup-helper.sh enable）"

# The runs are counted, so that whoever asked can tell this run's answer from an earlier one's.
runs=$(cat "$STATE/runs" 2>/dev/null || true)
case "$runs" in
"" | *[!0-9]*) runs=0 ;;
esac
runs=$((runs + 1))
printf '%s\n' "$runs" >"$STATE/runs"

# report STATE EXIT RESTART: the answer the service reads
report() {
	printf '{"run":%s,"state":"%s","exit":%s,"restart":%s,"at":%s}\n' "$runs" "$1" "$2" "$3" "$(date +%s)" >"$STATE/.status.$$"
	mv -f "$STATE/.status.$$" "$STATE/status"
}
on_docker() { id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qx docker; }

# service_off_docker: whether a process of the service's unit that runs as the account has not got
# the docker group -- an account put into the group by hand, say, and its service not started since.
# Read from the unit's control group; where that cannot be read, no.
service_off_docker() {
	gid=$(getent group docker 2>/dev/null | cut -d: -f3)
	[ -n "$gid" ] || return 1
	cgroup=$(systemctl show -p ControlGroup "$restart" 2>/dev/null | cut -d= -f2-)
	[ -n "$cgroup" ] || return 1
	for procs in "/sys/fs/cgroup$cgroup/cgroup.procs" "/sys/fs/cgroup/systemd$cgroup/cgroup.procs"; do
		[ -r "$procs" ] || continue
		while read -r pid; do
			[ "$(stat -c %U "/proc/$pid" 2>/dev/null)" = "$user" ] || continue
			grep '^Groups:' "/proc/$pid/status" 2>/dev/null | tr '\t ' '\n\n' | grep -qx "$gid" || return 0
		done <"$procs"
		return 1
	done
	return 1
}

: >"$STATE/log"
report running null false

if ! root_controlled "$here"; then
	say "没有执行：$here 里或它的上级目录里有不归 root 所有、或别的账号能改的东西，root 不该运行其中的脚本。" >>"$STATE/log"
	report failed 1 false
	exit 1
fi

was_on=0
! on_docker || was_on=1
code=0
sh "$here/install-docker.sh" --user "$user" >>"$STATE/log" 2>&1 || code=$?
# The service gets the docker group when systemd starts it again: needed when the account joined
# just now, and when it was in the group already while the service still runs without it.
again=false
if [ -n "$restart" ] && on_docker; then
	if [ "$was_on" = 0 ] || service_off_docker; then again=true; fi
fi

if [ "$code" = 0 ]; then
	report succeeded 0 "$again"
else
	report failed "$code" "$again"
fi
# Asked for after the answer is written, and without waiting: the restart can take as long as the
# service takes to stop.
if [ "$again" = true ]; then
	systemctl --no-block restart "$restart" >>"$STATE/log" 2>&1 || true
fi
exit "$code"
