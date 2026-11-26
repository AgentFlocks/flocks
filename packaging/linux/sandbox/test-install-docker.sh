#!/usr/bin/env bash
#
# Try install-docker.sh the way an offline customer machine runs it: in a container that runs
# systemd and has no network at all, from a sandbox/ directory build-sandbox-bundle.sh built.
# Prints PASS / FAIL per check and exits 1 when any failed.
#
#   packaging/linux/sandbox/test-install-docker.sh <sandbox dir> <image> [--keep]
#
#   <sandbox dir>  built for the architecture Docker runs containers on here
#   <image>        an image whose command is systemd (/sbin/init), with no Docker in it:
#                  the distribution to try (RHEL 8, Debian, ...)
#   --keep         leave the containers and the volume for a look (names are printed)
#
# The containers are privileged (Docker runs inside them) and are removed at the end.
# Environment: DOCKER (default "docker"); BOOT_WAIT, the seconds systemd gets to come up (default 300).
# A distribution whose systemd does not run on this host's cgroups (CentOS 7 on a cgroup v2 host)
# cannot be tried here.

set -euo pipefail

DOCKER="${DOCKER:-docker}"
BOOT_WAIT="${BOOT_WAIT:-300}"
[[ $# -ge 2 ]] || { sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
BUNDLE="$(cd "$1" && pwd)"
IMAGE="$2"
KEEP=0
[[ "${3:-}" != "--keep" ]] || KEEP=1
[[ -f "$BUNDLE/engine.txt" && -f "$BUNDLE/install-docker.sh" ]] || { echo "not a sandbox directory: $BUNDLE" >&2; exit 2; }
read -r ENGINE_VERSION _ < "$BUNDLE/engine.txt"
read -r IMAGE_NAME _ < "$BUNDLE/images.txt"

TAG="flocks-sandbox-test-$$"
MAIN="$TAG-main"
OTHER="$TAG-other"
HELPER="$TAG-helper"
VOLUME="$TAG-docker"
HELPER_VOLUME="$TAG-helper-docker"
FAILED=0

pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; FAILED=1; }
# check "what" command...: the command's exit status decides
check() {
  local what="$1"; shift
  if "$@" >/dev/null 2>&1; then pass "$what"; else fail "$what"; fi
}
cleanup() {
  if [[ "$KEEP" -eq 1 ]]; then
    echo "kept: containers $MAIN $OTHER $HELPER, volumes $VOLUME $HELPER_VOLUME"
    return
  fi
  "$DOCKER" rm -f "$MAIN" "$OTHER" "$HELPER" >/dev/null 2>&1 || true
  "$DOCKER" volume rm "$VOLUME" "$HELPER_VOLUME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# A machine: systemd as pid 1, no network, the package's sandbox/ where an install has it.
machine() {
  local name="$1"; shift
  "$DOCKER" run -d --name "$name" --hostname sandbox-test --privileged --cgroupns=host \
    -v /sys/fs/cgroup:/sys/fs/cgroup:rw --security-opt label=disable --tmpfs /run --tmpfs /run/lock \
    --network none -v "$BUNDLE:/opt/flocks/sandbox:ro" "$@" "$IMAGE" >/dev/null
  local state="" waited=0
  while [[ "$waited" -lt "$BOOT_WAIT" ]]; do
    state="$("$DOCKER" exec "$name" systemctl is-system-running 2>/dev/null || true)"
    case "$state" in running|degraded) return 0 ;; esac
    sleep 2
    waited=$((waited + 2))
  done
  echo "systemd did not come up in $name within ${BOOT_WAIT}s (state: ${state:-none}): this image cannot be tried here" >&2
  return 1
}
in_main() { "$DOCKER" exec "$MAIN" "$@"; }
INSTALL=(sh /opt/flocks/sandbox/install-docker.sh)

echo "== $IMAGE, sandbox $BUNDLE (docker $ENGINE_VERSION, image $IMAGE_NAME)"
# /var/lib/docker on a volume: the container's own root is an overlay, which Docker's cannot sit on.
machine "$MAIN" -v "$VOLUME:/var/lib/docker"
in_main sh -c 'id flocks >/dev/null 2>&1 || useradd -m flocks'
in_main sh -c '. /etc/os-release 2>/dev/null; echo "   $PRETTY_NAME, systemd $(systemctl --version | head -n 1 | cut -d" " -f2), iptables: $(command -v iptables || echo none)"'

if in_main sh -c 'command -v docker || command -v dockerd' >/dev/null 2>&1; then
  fail "the image must have no Docker of its own"
fi
check "the machine has no network" in_main sh -c '! (ip -o route show default 2>/dev/null | grep -q . ) '

# ---- before ----
if in_main "${INSTALL[@]}" --check >/dev/null 2>&1; then fail "--check before installing says it is not usable"; else pass "--check before installing says it is not usable"; fi
out="$(in_main runuser -u flocks -- "${INSTALL[@]}" 2>&1 || true)"
if [[ "$out" == *"要用 root 运行"* ]] && ! in_main test -e /opt/flocks-docker; then
  pass "an ordinary account is told to use root, and nothing is installed"
else
  fail "an ordinary account is told to use root, and nothing is installed: $out"
fi

# ---- install ----
if out="$(in_main "${INSTALL[@]}" --user flocks 2>&1)"; then
  pass "install-docker.sh --user flocks"
else
  fail "install-docker.sh --user flocks"
fi
printf '%s\n' "$out" | sed 's/^/   | /'
check "docker.service is active and enabled" in_main sh -c 'systemctl is-active docker && systemctl is-enabled docker'
got="$(in_main docker version --format '{{.Server.Version}}' 2>/dev/null || true)"
if [[ "$got" == "$ENGINE_VERSION" ]]; then pass "the daemon is the packaged $ENGINE_VERSION"; else fail "the daemon is the packaged $ENGINE_VERSION (got ${got:-nothing})"; fi
check "the programs are root's, in /opt/flocks-docker/bin" in_main sh -c 'test "$(stat -c %U:%a /opt/flocks-docker/bin/dockerd)" = root:755'
check "the image $IMAGE_NAME is loaded" in_main docker image inspect "$IMAGE_NAME"
check "the service account is in the docker group" in_main sh -c 'id -nG flocks | tr " " "\n" | grep -qx docker'
check "the service account reaches Docker (--check as flocks)" in_main runuser -l flocks -c 'sh /opt/flocks/sandbox/install-docker.sh --check'

# ---- the sandbox's own kind of container, as the service account ----
SANDBOX_RUN='docker run --rm --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges'
check "a sandbox container of the service account writes its workspace" in_main runuser -l flocks -c \
  "mkdir -p ~/ws && $SANDBOX_RUN --user \$(id -u):\$(id -g) -v ~/ws:/workspace -w /workspace $IMAGE_NAME sh -c 'echo hi > made-in-sandbox.txt' && test \"\$(stat -c %U ~/ws/made-in-sandbox.txt)\" = flocks"
check "the container has no network" in_main runuser -l flocks -c \
  "$SANDBOX_RUN $IMAGE_NAME python3 -c 'import socket,sys; sys.exit(0 if len(socket.if_nameindex()) == 1 else 1)'"

# ---- again, and after a restart ----
if out="$(in_main "${INSTALL[@]}" --user flocks 2>&1)" && [[ "$out" == *"不再安装"* && "$out" == *"已经在 docker 组里"* && "$out" == *"已经在这台机器上"* ]]; then
  pass "a second run changes nothing"
else
  fail "a second run changes nothing: $out"
fi
in_main systemctl restart docker
check "after the daemon restarts the image is still there and a container runs" in_main sh -c \
  "for i in 1 2 3 4 5 6 7 8 9 10; do docker version >/dev/null 2>&1 && break; sleep 1; done; $SANDBOX_RUN $IMAGE_NAME true"

# ---- a machine with a Docker of its own that is not running is left alone ----
machine "$OTHER"
"$DOCKER" exec "$OTHER" sh -c 'printf "#!/bin/sh\nexit 1\n" > /usr/bin/dockerd && chmod 755 /usr/bin/dockerd'
out="$("$DOCKER" exec "$OTHER" "${INSTALL[@]}" 2>&1 || true)"
if [[ "$out" == *"装了 Docker，但现在没有运行"* ]] && ! "$DOCKER" exec "$OTHER" test -e /opt/flocks-docker \
  && ! "$DOCKER" exec "$OTHER" test -e /etc/systemd/system/docker.service; then
  pass "a machine with its own Docker stopped is left alone"
else
  fail "a machine with its own Docker stopped is left alone: $out"
fi
# ---- a package for another architecture is refused ----
out="$("$DOCKER" exec "$OTHER" sh -c 'mkdir -p /tmp/other && cp /opt/flocks/sandbox/install-docker.sh /opt/flocks/sandbox/images.txt /tmp/other/ && echo "1.0 s390x" > /tmp/other/engine.txt && sh /tmp/other/install-docker.sh' 2>&1 || true)"
if [[ "$out" == *"这个安装包是 s390x 的"* ]]; then pass "a package for another architecture is refused"; else fail "a package for another architecture is refused: $out"; fi

# ---- the settings page's one-click install: root's helper, asked by the service account ----
# As an install made by root leaves it: the package's directory root's own, reached through a link
# that an upgrade points at the next release. The service is a unit of its own account, confined to
# a read-only view of the machine (ProtectSystem=strict), as a hardened service is.
machine "$HELPER" -v "$HELPER_VOLUME:/var/lib/docker"
in_helper() { "$DOCKER" exec "$HELPER" "$@"; }
SETUP=/opt/product/current/sandbox/setup-helper.sh
STATE=/var/lib/flocks-sandbox-setup
SOCK=/run/flocks-sandbox-setup.sock
# Asking is one connection to the socket, as the service makes it (python3 is in the images this
# is run with; nothing of the package needs it).
CLIENT=/usr/local/bin/ask-the-helper
in_helper sh -c 'mkdir -p /opt/product/releases/1 && cp -r /opt/flocks/sandbox /opt/product/releases/1/sandbox \
  && chown -R root:root /opt/product && chmod -R go-w /opt/product && ln -s releases/1 /opt/product/current'
in_helper sh -c 'for account in flocks other; do id $account >/dev/null 2>&1 || useradd -m $account; done'
in_helper sh -c "printf '%s\n' '#!/bin/sh' 'exec python3 -c \"import socket; s = socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect(\\\"$SOCK\\\"); s.close()\"' > $CLIENT && chmod 0755 $CLIENT"
in_helper sh -c 'mkdir -p /var/lib/flocks-test && chown flocks /var/lib/flocks-test \
  && printf "[Service]\nUser=flocks\nProtectSystem=strict\nReadWritePaths=/var/lib/flocks-test\nExecStart=/bin/sleep infinity\n" > /etc/systemd/system/flocks-test.service \
  && systemctl daemon-reload && systemctl start flocks-test'
service_pid() { in_helper systemctl show -p MainPID --value flocks-test; }
# ask: the service account connects, from inside the service's own view of the machine
ask() { in_helper nsenter -t "$(service_pid)" -m -- runuser -u flocks -- "$CLIENT" >/dev/null 2>&1 || true; }
# answered RUN: waits for the helper's answer of its run number RUN
answered() {
  local waited=0
  while [[ "$waited" -lt 240 ]]; do
    if in_helper sh -c "grep -q '\"run\":$1,\"state\":\"\\(succeeded\\|failed\\)\"' $STATE/status" 2>/dev/null; then return 0; fi
    sleep 2
    waited=$((waited + 2))
  done
  return 1
}
restarted_from() {  # OLD_PID: waits for the service to run as another process
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do [[ "$(service_pid)" != "$1" && "$(service_pid)" != 0 ]] && return 0; sleep 1; done
  return 1
}
on_docker_group='grep "^Groups:" /proc/$0/status | tr "\t " "\n\n" | grep -qx "$(getent group docker | cut -d: -f3)"'

check "no helper is left from a directory another account could change (exit 4)" in_helper sh -c \
  "mkdir -p /srv/shared && chmod 0777 /srv/shared && cp -r /opt/product/releases/1/sandbox /srv/shared/sandbox \
   && sh /srv/shared/sandbox/setup-helper.sh install --user flocks --restart flocks-test.service; test \$? = 4 \
   && ! systemctl is-active flocks-sandbox-setup.socket && ! test -e /etc/systemd/system/flocks-sandbox-setup.socket"
check "the helper is left: its socket listens, and only the account may connect" in_helper sh -c \
  "sh $SETUP install --user flocks --restart flocks-test.service --script $SETUP && systemctl is-active flocks-sandbox-setup.socket \
   && test \"\$(stat -c %U:%G:%a $SOCK)\" = root:flocks:660 && test \"\$(stat -c %U:%a $STATE)\" = root:755 \
   && runuser -u flocks -- test -w $SOCK && ! runuser -u other -- $CLIENT 2>/dev/null && sleep 3 && ! test -e $STATE/runs"
check "leaving it again, as an upgrade does, asks for nothing" in_helper sh -c \
  "sh $SETUP install --user flocks --restart flocks-test.service --script $SETUP && sleep 4 \
   && ! test -e $STATE/runs && ! test -e /opt/flocks-docker"
check "the service sees the machine read-only and can still ask" in_helper sh -c \
  "pid=\$(systemctl show -p MainPID --value flocks-test) \
   && ! nsenter -t \$pid -m -- sh -c ': > /etc/strict-probe' 2>/dev/null \
   && nsenter -t \$pid -m -- runuser -u flocks -- test -w $SOCK"
pid_before="$(service_pid)"
ask
answered 1 || true
check "asked by the account, root installs Docker and says a restart follows" in_helper sh -c \
  "grep -q '\"run\":1,\"state\":\"succeeded\",\"exit\":0,\"restart\":true' $STATE/status && test -x /opt/flocks-docker/bin/dockerd"
restarted_from "$pid_before" || true
pid_after="$(service_pid)"
check "the service was restarted, and runs with the docker group now" in_helper sh -c \
  "test '$pid_after' != '$pid_before' && test '$pid_after' != 0 && $on_docker_group" "$pid_after"
check "the account reaches Docker and the image is loaded" in_helper runuser -l flocks -c "docker image inspect $IMAGE_NAME"
ask
answered 2 || true
sleep 3
check "asked again, nothing is installed again and the service is left running" in_helper sh -c \
  "grep -q '\"run\":2,\"state\":\"succeeded\",\"exit\":0,\"restart\":false' $STATE/status && test \"\$(systemctl show -p MainPID --value flocks-test)\" = '$pid_after'"
check "a package directory that is not root's alone is not run" in_helper sh -c \
  "cp -r /opt/product/releases/1/sandbox /opt/loose && chown other /opt/loose/install-docker.sh && mkdir -p /tmp/loose-state \
   && ! FLOCKS_SANDBOX_SETUP_DIR=/tmp/loose-state sh /opt/loose/setup-helper.sh run --user flocks \
   && grep -q '\"state\":\"failed\"' /tmp/loose-state/status && grep -q '不归 root' /tmp/loose-state/log"
check "disable turns it off: the socket is gone and asking does nothing" in_helper sh -c \
  "sh $SETUP disable && ! systemctl is-active flocks-sandbox-setup.socket && ! test -e $SOCK \
   && ! runuser -u flocks -- $CLIENT 2>/dev/null && sleep 3 && test \"\$(cat $STATE/runs)\" = 2"
check "an install run again leaves a disabled helper off (exit 3), until enable" in_helper sh -c \
  "sh $SETUP install --user flocks --restart flocks-test.service --script $SETUP; test \$? = 3 \
   && ! systemctl is-active flocks-sandbox-setup.socket && sh $SETUP enable && systemctl is-active flocks-sandbox-setup.socket \
   && sh $SETUP install --user flocks --restart flocks-test.service --script $SETUP"
# An account that is in the group while its service still runs without it (put there by hand, the
# service not started since): asking restarts the service, which is all that was missing.
in_helper sh -c 'gpasswd -d flocks docker >/dev/null && systemctl restart flocks-test && sleep 1 && usermod -aG docker flocks'
pid_stale="$(service_pid)"
ask
answered 3 || true
restarted_from "$pid_stale" || true
pid_fresh="$(service_pid)"
check "a service still running without the group its account has is restarted" in_helper sh -c \
  "grep -q '\"run\":3,\"state\":\"succeeded\",\"exit\":0,\"restart\":true' $STATE/status && test '$pid_fresh' != '$pid_stale' && $on_docker_group" "$pid_fresh"

echo
if [[ "$FAILED" -eq 0 ]]; then echo "PASS: $IMAGE"; else echo "FAIL: $IMAGE"; fi
exit "$FAILED"
