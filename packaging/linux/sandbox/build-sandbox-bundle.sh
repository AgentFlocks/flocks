#!/usr/bin/env bash
#
# Build the sandbox/ directory an offline Linux package carries, so sandbox mode (tools run in a
# Docker container, see flocks/sandbox) works on a machine with no network: the Docker static
# binaries and the sandbox's default image, both pinned in versions.manifest.json ("sandbox") and
# checked against the digests there, with the script that installs them (install-docker.sh).
#
#   sandbox/
#     manifest.json         what is here; the runtime reads it (flocks/sandbox/engine.py)
#     engine.txt            "<docker version> <architecture>", for install-docker.sh
#     images.txt            "<image name> <archive>" a line, for install-docker.sh
#     docker/               dockerd, docker, containerd, containerd-shim-runc-v2, runc, docker-init, docker-proxy
#     images/<name>.tar.gz  `docker load` archives
#     install-docker.sh, docker.service, NOTICE.txt
#     setup-helper.sh       the root helper behind the settings page's one-click install
#
# The package puts it beside the source tree: /opt/flocks/sandbox (flocks-offline.run),
# runtime/sandbox (the enterprise release bundle). The runtime loads the image from it when the
# machine has none, and the settings page gives the command that installs the Docker in it.
#
# Usage:
#   packaging/linux/sandbox/build-sandbox-bundle.sh --arch x86_64|aarch64 --out DIR [--cache DIR]
#   --out    must not exist yet, or be empty
#   --cache  keeps the downloads between builds (default ~/.cache/flocks-offline-build/sandbox)
#
# Nothing here needs Docker or the target architecture: it runs on the build machine as it is.
#
# Environment overrides (mirrors; what is fetched is checked against the pinned digests):
#   FLOCKS_DOCKER_STATIC_BASE_URL   instead of https://download.docker.com/linux/static/stable
#   FLOCKS_SANDBOX_REGISTRY_MIRROR  a registry mirror, host[/prefix], to fetch the image from
#   FLOCKS_SANDBOX_IMAGE_ARCHIVE    a `docker save` archive of the image for the architecture, used
#                                   as it is instead of fetching: it must carry the image's name and
#                                   be for --arch; what is in it is not held to the pinned digest

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST="$SCRIPT_DIR/../versions.manifest.json"
ARCH=""
OUT=""
CACHE="${FLOCKS_CACHE_ROOT:-${XDG_CACHE_HOME:-$HOME/.cache}/flocks-offline-build}/sandbox"
# What dockerd needs beside itself; ctr (containerd's own debugging client) stays out.
PROGRAMS=(dockerd docker containerd containerd-shim-runc-v2 runc docker-init docker-proxy)

info() { printf '[build-sandbox-bundle] %s\n' "$*"; }
fail() { printf '[build-sandbox-bundle] error: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,/^set -euo pipefail/{/^#/p;}' "$0"; exit 2; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --arch) ARCH="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --cache) CACHE="$2"; shift 2 ;;
    --manifest) MANIFEST="$2"; shift 2 ;;
    -h|--help) usage ;;
    *) fail "unknown argument $1" ;;
  esac
done
[[ -n "$ARCH" && -n "$OUT" ]] || usage
case "$ARCH" in
  x86_64|aarch64) ;;
  *) fail "--arch must be x86_64 or aarch64, got $ARCH" ;;
esac
[[ -f "$MANIFEST" ]] || fail "no $MANIFEST"
if [[ -e "$OUT" ]] && [[ -n "$(ls -A "$OUT" 2>/dev/null)" ]]; then
  fail "$OUT exists and is not empty"
fi
command -v python3 >/dev/null || fail "python3 is needed"
command -v curl >/dev/null || fail "curl is needed"

# One value of the manifest's "sandbox" section; empty when it is not there.
manifest_get() {
  python3 - "$MANIFEST" "$@" <<'PY'
import json, sys
node = json.load(open(sys.argv[1], encoding="utf-8")).get("sandbox") or {}
for key in sys.argv[2:]:
    node = node.get(key) if isinstance(node, dict) else None
    if node is None:
        break
print("" if node is None else node)
PY
}
sha256_of() {
  python3 -c 'import hashlib,sys
d=hashlib.sha256()
with open(sys.argv[1],"rb") as f:
    for c in iter(lambda: f.read(1<<20), b""): d.update(c)
print(d.hexdigest())' "$1"
}

DOCKER_VERSION="$(manifest_get docker version)"
DOCKER_SHA256="$(manifest_get docker sha256 "$ARCH")"
DOCKER_BASE_URL="${FLOCKS_DOCKER_STATIC_BASE_URL:-$(manifest_get docker base_url)}"
IMAGE_REF="$(manifest_get image ref)"
IMAGE_SOURCE="$(manifest_get image source)"
IMAGE_DIGEST="$(manifest_get image digest "$ARCH")"
[[ -n "$DOCKER_VERSION" && -n "$DOCKER_SHA256" && -n "$DOCKER_BASE_URL" ]] \
  || fail "versions.manifest.json has no sandbox.docker version / sha256.$ARCH / base_url"
[[ -n "$IMAGE_REF" && -n "$IMAGE_SOURCE" && -n "$IMAGE_DIGEST" ]] \
  || fail "versions.manifest.json has no sandbox.image ref / source / digest.$ARCH"
case "$IMAGE_REF" in
  *[!A-Za-z0-9._:/-]*|"") fail "unexpected image name: $IMAGE_REF" ;;
esac

mkdir -p "$CACHE" "$OUT"
CACHE="$(cd "$CACHE" && pwd)"
OUT="$(cd "$OUT" && pwd)"

# ---------------------------------------------------------------------------
# Docker static binaries
# ---------------------------------------------------------------------------
DOCKER_ARCHIVE="$CACHE/docker-$DOCKER_VERSION-$ARCH.tgz"
if [[ -s "$DOCKER_ARCHIVE" ]] && [[ "$(sha256_of "$DOCKER_ARCHIVE")" == "$DOCKER_SHA256" ]]; then
  info "cached: $(basename "$DOCKER_ARCHIVE")"
else
  URL="${DOCKER_BASE_URL%/}/$ARCH/docker-$DOCKER_VERSION.tgz"
  info "download: $URL"
  curl -fL --retry 3 --retry-delay 5 --connect-timeout 30 -o "$DOCKER_ARCHIVE.partial" "$URL"
  GOT="$(sha256_of "$DOCKER_ARCHIVE.partial")"
  if [[ "$GOT" != "$DOCKER_SHA256" ]]; then
    mv "$DOCKER_ARCHIVE.partial" "$DOCKER_ARCHIVE.rejected"
    fail "docker-$DOCKER_VERSION.tgz for $ARCH has sha256 $GOT, versions.manifest.json pins $DOCKER_SHA256 (kept as $DOCKER_ARCHIVE.rejected)"
  fi
  mv "$DOCKER_ARCHIVE.partial" "$DOCKER_ARCHIVE"
fi
mkdir -p "$OUT/docker"
for program in "${PROGRAMS[@]}"; do
  # Extracted by name to standard output: nothing else the archive may hold lands in the bundle.
  tar -xzOf "$DOCKER_ARCHIVE" "docker/$program" > "$OUT/docker/$program" \
    || fail "docker-$DOCKER_VERSION.tgz has no docker/$program"
  [[ -s "$OUT/docker/$program" ]] || fail "docker/$program came out empty"
  chmod 0755 "$OUT/docker/$program"
done
# The programs are for the package's architecture and need no libraries from the machine.
python3 - "$ARCH" "$OUT/docker" "${PROGRAMS[@]}" <<'PY'
import struct, sys
arch, directory, programs = sys.argv[1], sys.argv[2], sys.argv[3:]
machines = {"x86_64": 62, "aarch64": 183}
for program in programs:
    with open(f"{directory}/{program}", "rb") as handle:
        header = handle.read(64)
        if header[:4] != b"\x7fELF" or header[4] != 2:
            sys.exit(f"docker/{program} is not a 64-bit ELF program")
        machine = struct.unpack_from("<H", header, 18)[0]
        if machine != machines[arch]:
            sys.exit(f"docker/{program} is for ELF machine {machine}, not {arch}")
        phoff, = struct.unpack_from("<Q", header, 32)
        phentsize, phnum = struct.unpack_from("<HH", header, 54)
        handle.seek(phoff)
        for _ in range(phnum):
            entry = handle.read(phentsize)
            if struct.unpack_from("<I", entry, 0)[0] == 3:  # PT_INTERP: a dynamic loader
                sys.exit(f"docker/{program} is dynamically linked; the offline package needs the static build")
PY
info "docker $DOCKER_VERSION ($ARCH): ${PROGRAMS[*]}"

# ---------------------------------------------------------------------------
# the sandbox image
# ---------------------------------------------------------------------------
IMAGE_FILE="images/$(printf '%s' "$IMAGE_REF" | tr '/:' '--').tar.gz"
mkdir -p "$OUT/images"
if [[ -n "${FLOCKS_SANDBOX_IMAGE_ARCHIVE:-}" ]]; then
  [[ -f "$FLOCKS_SANDBOX_IMAGE_ARCHIVE" ]] || fail "FLOCKS_SANDBOX_IMAGE_ARCHIVE=$FLOCKS_SANDBOX_IMAGE_ARCHIVE is not a file"
  info "image: $FLOCKS_SANDBOX_IMAGE_ARCHIVE (given, not fetched)"
  # It has to say it is this image, or `docker load` leaves the sandbox without one.
  python3 - "$FLOCKS_SANDBOX_IMAGE_ARCHIVE" "$IMAGE_REF" "$OUT/$IMAGE_FILE" "$OUT/image.json" "$ARCH" <<'PY'
import gzip, hashlib, json, shutil, sys, tarfile
source, ref, target, record, arch = sys.argv[1:6]
wanted = {"x86_64": "amd64", "aarch64": "arm64"}[arch]
with tarfile.open(source) as archive:
    try:
        manifest = json.load(archive.extractfile("manifest.json"))
    except (KeyError, TypeError, ValueError):
        sys.exit(f"{source} is not a docker save archive (no manifest.json)")
    tags = [tag for entry in manifest for tag in (entry.get("RepoTags") or [])]
    named = [entry for entry in manifest if ref in (entry.get("RepoTags") or [])]
    if not named:
        sys.exit(f"{source} carries {tags or 'no image name'}, not {ref}: docker save it by that name")
    # The image under that name has to be the package's architecture: one archive handed to
    # the builds of both would otherwise ship in both.
    try:
        image_config = json.load(archive.extractfile(named[0]["Config"]))
    except (KeyError, TypeError, ValueError):
        sys.exit(f"{source}: the configuration of {ref} cannot be read")
    if image_config.get("os") != "linux" or image_config.get("architecture") != wanted:
        sys.exit(f"{source}: {ref} is a {image_config.get('os')}/{image_config.get('architecture')} image, "
                 f"this package is for linux/{wanted}")
manifest = named
with open(source, "rb") as handle:
    compressed = handle.read(2) == b"\x1f\x8b"
if compressed:
    shutil.copyfile(source, target)
else:
    with open(source, "rb") as handle, open(target, "wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as out:
            shutil.copyfileobj(handle, out, 1 << 20)
digest = hashlib.sha256()
with open(target, "rb") as handle:
    for chunk in iter(lambda: handle.read(1 << 20), b""):
        digest.update(chunk)
config = manifest[0].get("Config", "")
json.dump({"ref": ref, "source": "given archive", "sha256": digest.hexdigest(),
           "image_id": "sha256:" + config.rsplit("/", 1)[-1].split(".", 1)[0] if config else None},
          open(record, "w", encoding="utf-8"))
PY
else
  info "image: $IMAGE_SOURCE@$IMAGE_DIGEST as $IMAGE_REF"
  python3 "$SCRIPT_DIR/export_image.py" export --image "$IMAGE_SOURCE" --digest "$IMAGE_DIGEST" \
    --arch "$ARCH" --tag "$IMAGE_REF" --out "$OUT/$IMAGE_FILE" --cache "$CACHE/image" > "$OUT/image.json"
fi

# ---------------------------------------------------------------------------
# what the installer and the runtime read
# ---------------------------------------------------------------------------
cp "$SCRIPT_DIR/install-docker.sh" "$SCRIPT_DIR/setup-helper.sh" "$SCRIPT_DIR/docker.service" "$OUT/"
chmod 0755 "$OUT/install-docker.sh" "$OUT/setup-helper.sh"
printf '%s %s\n' "$DOCKER_VERSION" "$ARCH" > "$OUT/engine.txt"
printf '%s %s\n' "$IMAGE_REF" "$IMAGE_FILE" > "$OUT/images.txt"
python3 - "$OUT" "$ARCH" "$DOCKER_VERSION" "$DOCKER_SHA256" "$IMAGE_FILE" <<'PY'
import json, os, sys
out, arch, docker_version, docker_sha256, image_file = sys.argv[1:6]
image = json.load(open(os.path.join(out, "image.json"), encoding="utf-8"))
os.unlink(os.path.join(out, "image.json"))
manifest = {
    "kind": "flocks-sandbox-bundle",
    "schema": 1,
    "arch": arch,
    "docker": {"version": docker_version, "dir": "docker", "archive_sha256": docker_sha256},
    "images": [{
        "ref": image["ref"],
        "archive": image_file,
        "sha256": image["sha256"],
        "image_id": image.get("image_id"),
        "source": image.get("source"),
    }],
}
with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as handle:
    json.dump(manifest, handle, indent=2, sort_keys=True)
    handle.write("\n")
with open(os.path.join(out, "NOTICE.txt"), "w", encoding="utf-8") as handle:
    handle.write(
        "This directory carries third-party software for the Flocks sandbox, unmodified:\n\n"
        f"- docker/: Docker Engine {docker_version} static binaries ({arch}), Apache License 2.0,\n"
        "  from https://download.docker.com/linux/static/stable/ . Sources: https://github.com/moby/moby,\n"
        "  https://github.com/docker/cli, https://github.com/containerd/containerd,\n"
        "  https://github.com/opencontainers/runc, https://github.com/krallin/tini .\n"
        f"- {image_file}: the container image {image['ref']} ({image.get('source')}),\n"
        "  the Docker Official Image of Python on Debian. It contains software under several licences\n"
        "  (the PSF licence, the GPL and others); the licence texts are inside the image under\n"
        "  /usr/share/doc/*/copyright, and the sources are those of https://github.com/docker-library/python\n"
        "  and of Debian (https://sources.debian.org).\n"
    )
PY
# Every account reads and runs it; nobody but its owner writes (the release bundles require both).
chmod -R a+rX,go-w "$OUT"
info "done: $OUT ($(du -sh "$OUT" | awk '{print $1}')), docker $DOCKER_VERSION, image $IMAGE_REF"
