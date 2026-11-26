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
VOLUME="$TAG-docker"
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
    echo "kept: containers $MAIN $OTHER, volume $VOLUME"
    return
  fi
  "$DOCKER" rm -f "$MAIN" "$OTHER" >/dev/null 2>&1 || true
  "$DOCKER" volume rm "$VOLUME" >/dev/null 2>&1 || true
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

echo
if [[ "$FAILED" -eq 0 ]]; then echo "PASS: $IMAGE"; else echo "FAIL: $IMAGE"; fi
exit "$FAILED"
