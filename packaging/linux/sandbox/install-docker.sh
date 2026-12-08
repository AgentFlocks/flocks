#!/bin/sh
# Makes this machine able to run the Flocks sandbox from what the offline package carries, with no
# network: installs the Docker beside this script when the machine has none, lets the service's
# account use it, loads the sandbox image and runs one container to see that it works.
#
#   sudo sh install-docker.sh [--user ACCOUNT]... [--check]
#
# A machine whose Docker already answers keeps it: only the account and the image are seen to.
# One that has a Docker that is not running is left alone (start it, then run this again).
# Otherwise the static binaries go to /opt/flocks-docker/bin and run as docker.service under
# systemd, the usual way to install Docker from binaries. Run again, it changes nothing that is
# already in place. Nothing is ever removed.
#
# The directory this script is in is the package's sandbox/ (build-sandbox-bundle.sh): docker/,
# images/, engine.txt (version and architecture), images.txt (one "name archive" a line),
# docker.service.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
prefix=/opt/flocks-docker
unit=/etc/systemd/system/docker.service
daemon_json=/etc/docker/daemon.json
programs="dockerd docker containerd containerd-shim-runc-v2 runc docker-init docker-proxy"
# How long a daemon just started gets to answer.
start_wait=90

say() { printf '%s\n' "$*"; }
warn() { printf '注意：%s\n' "$*" >&2; }
die() {
	printf '沙箱没有准备好：%s\n' "$*" >&2
	exit 1
}

usage() {
	cat <<EOF
用法：sudo sh $0 [--user 账号]... [--check]

让这台机器能跑 Flocks 的沙箱（Docker 容器），用的都是安装包里带的，不用联网：
  1. 机器上没有 Docker 时，把自带的 Docker 装到 ${prefix}，注册成 systemd 的 docker 服务并启动；
     机器上的 Docker 已经可用就不动它。
  2. 把 --user 给的账号加进 docker 组（运行 Flocks 的账号要能用 Docker；root 不用给）。
     docker 组的账号等于能以 root 身份操作这台机器，以该账号运行的程序都有这个能力。
  3. 导入沙箱镜像，试跑一个容器。

选项：
  --user 账号   运行 Flocks 服务的账号，可以给多个
  --check       只看现在能不能用，什么都不改（不用 root）
  -h, --help    显示这段说明

装好后回到网页的「设置 → 偏好设置 → 使用沙箱模式执行」点「重新检测」，再打开开关。
EOF
}

users= check=
while [ "$#" -gt 0 ]; do
	case "$1" in
	--user)
		[ "$#" -ge 2 ] || die "--user 后面要跟账号名"
		users="$users $2"
		shift 2
		;;
	--user=*)
		users="$users ${1#*=}"
		shift
		;;
	--check)
		check=1
		shift
		;;
	-h | --help)
		usage
		exit 0
		;;
	*)
		usage >&2
		die "不认识的参数 $1"
		;;
	esac
done

[ "$(uname -s)" = Linux ] || die "只支持 Linux"
[ -f "$here/engine.txt" ] && [ -f "$here/images.txt" ] || die "$here 不是安装包里的 sandbox 目录（缺 engine.txt 或 images.txt）"
read -r engine_version engine_arch <"$here/engine.txt" || true
[ -n "${engine_version:-}" ] && [ -n "${engine_arch:-}" ] || die "$here/engine.txt 读不出版本和架构"
machine=$(uname -m)
case "$machine" in
arm64) machine=aarch64 ;;
amd64) machine=x86_64 ;;
esac
[ "$machine" = "$engine_arch" ] || die "这个安装包是 ${engine_arch} 的，这台机器是 ${machine}"

# The docker program to talk to the daemon with: the machine's own, ours once installed, else the
# one in the package (it talks to any daemon on the default socket).
docker_program() {
	if command -v docker >/dev/null 2>&1; then
		command -v docker
	elif [ -x "$prefix/bin/docker" ]; then
		printf '%s\n' "$prefix/bin/docker"
	else
		printf '%s\n' "$here/docker/docker"
	fi
}

# engine_version_now: the version of the daemon that answers, nothing when none does.
engine_version_now() {
	"$(docker_program)" version --format '{{.Server.Version}}' 2>/dev/null || true
}

# A Docker that is on the machine and is not the one this script installs.
other_docker() {
	for program in /usr/bin/dockerd /usr/sbin/dockerd /usr/local/bin/dockerd /usr/libexec/docker/dockerd; do
		[ ! -e "$program" ] || return 0
	done
	found=$(command -v dockerd 2>/dev/null || true)
	if [ -n "$found" ] && [ "$found" != "$prefix/bin/dockerd" ]; then
		return 0
	fi
	if command -v systemctl >/dev/null 2>&1 && systemctl cat docker.service >/dev/null 2>&1; then
		systemctl cat docker.service 2>/dev/null | grep -q "$prefix/bin/dockerd" || return 0
	fi
	return 1
}

# The docker command of podman-docker is podman: no daemon to install beside or to start.
is_podman() {
	command -v docker >/dev/null 2>&1 && docker --version 2>&1 | grep -qi podman
}

have_systemd() {
	[ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1
}

if [ -n "$check" ]; then
	version=$(engine_version_now)
	if [ -z "$version" ]; then
		say "Docker 现在不可用（没有安装、没有运行，或者当前账号没有权限）。"
		exit 1
	fi
	say "Docker ${version} 可用。"
	status=0
	while read -r name archive; do
		[ -n "$name" ] || continue
		if "$(docker_program)" image inspect "$name" >/dev/null 2>&1 </dev/null; then
			say "沙箱镜像 ${name} 已导入。"
		else
			say "沙箱镜像 ${name} 还没有导入。"
			status=1
		fi
	done <"$here/images.txt"
	exit "$status"
fi

[ "$(id -u)" = 0 ] || die "要用 root 运行（命令前面加 sudo）"

# ---- 1. the engine ----
version=$(engine_version_now)
if [ -n "$version" ]; then
	say "这台机器的 Docker ${version} 已经可用，不再安装。"
elif is_podman; then
	die "这台机器的 docker 命令是 podman 的兼容层（podman-docker），沙箱没有在 podman 上验证过。要用安装包自带的 Docker，先卸载 podman-docker 再运行本脚本"
elif other_docker; then
	die "这台机器装了 Docker，但现在没有运行（或没有响应）。先把它启动起来，比如 systemctl start docker，再运行本脚本"
else
	have_systemd || die "这台机器没有 systemd，没法把 Docker 注册成服务。${here}/docker 里是 Docker ${engine_version} 的程序：放进 PATH 后以 root 启动 dockerd，再运行本脚本"
	for program in $programs; do
		[ -f "$here/docker/$program" ] || die "安装包里缺 docker/${program}"
	done
	if [ -x "$prefix/bin/dockerd" ] && [ -f "$unit" ]; then
		say "自带的 Docker 已经装在 ${prefix}，没有在运行：启动它。"
	else
		say "安装自带的 Docker ${engine_version} 到 ${prefix} ..."
		install -d -m 0755 "$prefix" "$prefix/bin"
		for program in $programs; do
			install -m 0755 "$here/docker/$program" "$prefix/bin/$program"
		done
		printf '%s\n' "$engine_version" >"$prefix/VERSION"
		# On SELinux machines new files take their directory's label; the policy's own for
		# /opt/*/bin is what systemd may execute.
		if command -v restorecon >/dev/null 2>&1; then
			restorecon -R "$prefix" 2>/dev/null || true
		fi
		# The daemon gives its socket to this group; without it only root reaches Docker.
		if ! getent group docker >/dev/null 2>&1; then
			if command -v groupadd >/dev/null 2>&1; then
				groupadd --system docker
			else
				warn "没有 groupadd，建不了 docker 组：只有 root 能用 Docker"
			fi
		fi
		# Docker sets up container networking with iptables and does not start without it. A machine
		# that has none gets containers without outbound networking instead of no Docker at all; a
		# daemon.json that is already there is the administrator's and is left as it is.
		if ! command -v iptables >/dev/null 2>&1 && [ ! -e "$daemon_json" ]; then
			install -d -m 0755 "$(dirname "$daemon_json")"
			printf '{\n  "iptables": false,\n  "ip6tables": false\n}\n' >"$daemon_json"
			warn "这台机器没有 iptables：Docker 按不配置防火墙规则的方式启动（写在 ${daemon_json}），容器访问不了外部网络，沙箱默认也不需要。以后装了 iptables，删掉这个文件里的两行再 systemctl restart docker"
		fi
		sed "s|@PREFIX@|$prefix|g" "$here/docker.service" >"$unit"
		chmod 0644 "$unit"
		# The docker command for people at a shell; the service finds its programs by the unit's PATH.
		if [ -d /usr/local/bin ] && [ ! -e /usr/local/bin/docker ] && [ ! -L /usr/local/bin/docker ]; then
			ln -s "$prefix/bin/docker" /usr/local/bin/docker
		fi
		systemctl daemon-reload
	fi
	systemctl enable docker >/dev/null 2>&1 || warn "没能把 docker 服务设成开机自启：systemctl enable docker"
	if ! systemctl start docker; then
		systemctl status docker --no-pager -l 2>&1 | tail -n 20 >&2 || true
		die "Docker 没有启动起来，原因看上面，或者 journalctl -u docker -n 50 --no-pager"
	fi
	waited=0
	while :; do
		version=$(engine_version_now)
		[ -z "$version" ] || break
		[ "$waited" -lt "$start_wait" ] || die "Docker 启动后 ${start_wait} 秒没有响应：journalctl -u docker -n 50 --no-pager"
		sleep 2
		waited=$((waited + 2))
	done
	say "Docker ${version} 已经启动，以后开机自启（systemctl status docker）。"
fi
docker=$(docker_program)

# ---- 2. the accounts that run Flocks ----
added=
for account in $users; do
	[ "$account" != root ] || continue
	if ! id "$account" >/dev/null 2>&1; then
		warn "没有账号 ${account}，跳过"
		continue
	fi
	if ! getent group docker >/dev/null 2>&1; then
		warn "这台机器没有 docker 组（Docker 的 socket 只有 root 能用），没法给 ${account} 授权"
		continue
	fi
	if id -nG "$account" | tr ' ' '\n' | grep -qx docker; then
		say "账号 ${account} 已经在 docker 组里。"
		continue
	fi
	if command -v usermod >/dev/null 2>&1; then
		usermod -aG docker "$account"
	elif command -v gpasswd >/dev/null 2>&1; then
		gpasswd -a "$account" docker >/dev/null
	else
		warn "没有 usermod 也没有 gpasswd，没法把 ${account} 加进 docker 组"
		continue
	fi
	added="$added $account"
	say "已把账号 ${account} 加进 docker 组。"
	say "  注意：能用 Docker 就等于能以 root 身份操作这台机器（docker 组的性质），以 ${account} 身份运行的程序都有这个能力，"
	say "  包括沙箱模式关闭时智能体在服务器上直接执行的命令。只在信任能使用 Flocks 的人时这样做，并保持沙箱模式开启。"
done

# ---- 3. the sandbox image ----
first=
while read -r name archive; do
	[ -n "$name" ] || continue
	[ -n "$first" ] || first=$name
	# </dev/null: the loop reads images.txt on standard input, and docker must not.
	if "$docker" image inspect "$name" >/dev/null 2>&1 </dev/null; then
		say "沙箱镜像 ${name} 已经在这台机器上。"
		continue
	fi
	[ -f "$here/$archive" ] || die "安装包里缺镜像文件 ${archive}"
	say "导入沙箱镜像 ${name} ..."
	"$docker" load -i "$here/$archive" >/dev/null </dev/null || die "镜像 ${name} 导入失败（${here}/${archive}）"
	"$docker" image inspect "$name" >/dev/null 2>&1 </dev/null || die "导入 ${archive} 之后还是没有镜像 ${name}"
done <"$here/images.txt"
[ -n "$first" ] || die "$here/images.txt 里没有镜像"

# ---- 4. one container, the way the sandbox runs its own ----
if ! output=$("$docker" run --rm --pull never --network none --read-only --cap-drop ALL \
	--security-opt no-new-privileges "$first" true 2>&1 </dev/null); then
	printf '%s\n' "$output" >&2
	die "Docker 跑不起沙箱容器，原因看上面"
fi

say
say "沙箱可以用了：Docker ${version}，镜像 ${first}。"
if [ -n "$added" ]; then
	say "账号${added} 刚加进 docker 组，Flocks 服务要重启一次才能用上：用 systemd 管的 systemctl restart 对应的服务；"
	say "自己用 flocks 命令启动的，退出登录重新登录后执行 flocks restart。"
fi
say "然后到网页的「设置 → 偏好设置 → 使用沙箱模式执行」点「重新检测」，打开开关。"
