#!/usr/bin/env python3
"""Fetch one container image from its registry, pinned by digest, as a `docker load` archive.

The offline packages carry the sandbox's image, since an offline machine cannot pull it. This
writes that archive without a Docker daemon: the build machine's own images and tags are not
touched, the target architecture need not be the build machine's, and every byte is checked
against the digest pinned in versions.manifest.json, so a registry mirror is as good as the
registry itself.

  export_image.py resolve --image docker.io/library/python:slim
      the per-architecture digests behind a tag: what to pin when bumping the image

  export_image.py export --image docker.io/library/python --digest sha256:... --arch aarch64 \
      --tag python:slim --out python-slim.tar.gz [--cache DIR]
      the archive (the layout `docker save` writes: manifest.json, the image config and the
      layers uncompressed), gzip-compressed, loadable with `docker load -i`

FLOCKS_SANDBOX_REGISTRY_MIRROR=<host[/prefix]> fetches from a mirror instead (the repository
path is appended as it is on the registry). HTTPS_PROXY and friends are honoured.

Only the standard library, and nothing newer than Python 3.6: it runs on the build image
(UBI 8). With a warm --cache an export needs no network at all.
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
GZIP_LAYER_TYPES = (
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
)
PLAIN_LAYER_TYPES = (
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.docker.image.rootfs.diff.tar",
)
# The architecture names of the packages (uname -m) and of image configs.
ARCHITECTURES = {"x86_64": "amd64", "aarch64": "arm64"}
CHUNK = 1 << 20
TIMEOUT = 120


class ExportError(Exception):
    pass


def split_image(image):
    """`docker.io/library/python:slim` -> (registry, repository, tag or None)."""
    name, _, tag = image.partition("@")[0], "", None
    last = name.rsplit("/", 1)[-1]
    if ":" in last:
        name, tag = name.rsplit(":", 1)
    first, slash, rest = name.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        registry, repository = first, rest
    else:
        registry, repository = "docker.io", name
    if registry in ("docker.io", "index.docker.io"):
        registry = "docker.io"
        if "/" not in repository:
            repository = "library/" + repository
    return registry, repository, tag


class Registry:
    """The pull half of the registry API, for one repository."""

    def __init__(self, registry, repository, mirror=None):
        if mirror:
            mirror = mirror.strip().rstrip("/")
            mirror = re.sub(r"^https?://", "", mirror)
            host, _, prefix = mirror.partition("/")
            self.host = host
            self.repository = (prefix + "/" if prefix else "") + repository
        else:
            self.host = "registry-1.docker.io" if registry == "docker.io" else registry
            self.repository = repository
        self.token = None

    def _open(self, path, accept=()):
        url = "https://%s/v2/%s/%s" % (self.host, self.repository, path)
        for attempt in (1, 2):
            request = urllib.request.Request(url)
            if accept:
                # One header naming every type: add_header keeps only the last of a name,
                # and a registry that negotiates by type refuses an OCI manifest it was
                # not told is acceptable.
                request.add_header("Accept", ", ".join(accept))
            if self.token:
                request.add_header("Authorization", "Bearer " + self.token)
            try:
                return urllib.request.urlopen(request, timeout=TIMEOUT)
            except urllib.error.HTTPError as error:
                challenge = error.headers.get("WWW-Authenticate", "")
                if error.code != 401 or attempt == 2 or not challenge.lower().startswith("bearer"):
                    raise ExportError("%s: HTTP %s %s" % (url, error.code, error.reason))
                self.token = self._token(challenge)
            except urllib.error.URLError as error:
                raise ExportError("%s: %s" % (url, error.reason))
        raise ExportError("%s: not authorised" % url)

    def _token(self, challenge):
        fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        realm = fields.pop("realm", "")
        if not realm.startswith("https://"):
            raise ExportError("the registry's token service is not https: %r" % realm)
        query = urllib.parse.urlencode({key: fields[key] for key in ("service", "scope") if key in fields})
        try:
            with urllib.request.urlopen(realm + ("?" + query if query else ""), timeout=TIMEOUT) as response:
                body = json.load(response)
        except (urllib.error.URLError, ValueError) as error:
            raise ExportError("%s: %s" % (realm, error))
        token = body.get("token") or body.get("access_token")
        if not token:
            raise ExportError("%s gave no token" % realm)
        return token

    def manifest(self, reference, cache=None):
        """(media type, bytes) of a manifest or an index.

        One asked for by digest is checked against it, and kept in *cache*: the next export
        of the same pin reads it from there.
        """
        pinned = reference.startswith("sha256:")
        cached = os.path.join(cache, "manifests", reference.replace(":", "-") + ".json") if cache and pinned else None
        if cached and os.path.isfile(cached) and file_sha256(cached) == reference:
            with open(cached, "rb") as handle:
                body = handle.read()
            return json.loads(body.decode("utf-8")).get("mediaType", ""), body
        with self._open("manifests/" + reference, MANIFEST_TYPES + INDEX_TYPES) as response:
            body = response.read()
            media_type = response.headers.get("Content-Type", "").split(";")[0].strip()
        if pinned and "sha256:" + hashlib.sha256(body).hexdigest() != reference:
            raise ExportError("the manifest the registry sent is not %s" % reference)
        if not media_type:
            media_type = json.loads(body.decode("utf-8")).get("mediaType", "")
        if cached:
            os.makedirs(os.path.dirname(cached), exist_ok=True)
            with open(cached + ".partial", "wb") as handle:
                handle.write(body)
            os.replace(cached + ".partial", cached)
        return media_type, body

    def blob(self, digest, size, cache):
        """The path of a blob in *cache*, downloaded when it is not there; always checked."""
        path = os.path.join(cache, "blobs", digest.replace(":", "-"))
        if os.path.isfile(path) and file_sha256(path) == digest:
            return path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        partial = path + ".partial"
        digester = hashlib.sha256()
        written = 0
        with self._open("blobs/" + digest) as response, open(partial, "wb") as out:
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                digester.update(chunk)
                out.write(chunk)
                written += len(chunk)
        if "sha256:" + digester.hexdigest() != digest or (size is not None and written != size):
            os.unlink(partial)
            raise ExportError("blob %s arrived damaged (%d bytes)" % (digest, written))
        os.replace(partial, path)
        return path


def file_sha256(path):
    digester = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digester.update(chunk)
    return "sha256:" + digester.hexdigest()


def platform_digests(index):
    """{architecture: digest} of the Linux images of an index (no variants but arm64's v8)."""
    found = {}
    for entry in index.get("manifests") or []:
        platform = entry.get("platform") or {}
        if platform.get("os") != "linux":
            continue
        architecture = platform.get("architecture")
        if platform.get("variant") not in (None, "", "v8"):
            continue
        for name, value in ARCHITECTURES.items():
            if value == architecture and name not in found:
                found[name] = entry.get("digest")
    return found


def resolve(args):
    registry, repository, tag = split_image(args.image)
    client = Registry(registry, repository, args.registry_mirror)
    media_type, body = client.manifest(tag or "latest")
    document = json.loads(body.decode("utf-8"))
    result = {"image": "%s/%s" % (registry, repository), "tag": tag or "latest"}
    if media_type in INDEX_TYPES or "manifests" in document:
        result["index"] = "sha256:" + hashlib.sha256(body).hexdigest()
        result["digest"] = platform_digests(document)
    else:
        raise ExportError("%s is a single image, not a multi-architecture tag; pin its digest directly" % args.image)
    json.dump(result, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def uncompressed_layer(path, media_type, diff_id, cache):
    """The layer as a plain tar whose sha256 is *diff_id*, the way `docker load` takes it."""
    target = os.path.join(cache, "layers", diff_id.replace(":", "-") + ".tar")
    if os.path.isfile(target) and file_sha256(target) == diff_id:
        return target
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if media_type in PLAIN_LAYER_TYPES:
        source = open(path, "rb")
    elif media_type in GZIP_LAYER_TYPES:
        source = gzip.open(path, "rb")
    else:
        raise ExportError(
            "layer of type %s: only gzip layers are unpacked here; give a `docker save` archive "
            "with FLOCKS_SANDBOX_IMAGE_ARCHIVE instead" % media_type
        )
    digester = hashlib.sha256()
    partial = target + ".partial"
    with source, open(partial, "wb") as out:
        while True:
            chunk = source.read(CHUNK)
            if not chunk:
                break
            digester.update(chunk)
            out.write(chunk)
    if "sha256:" + digester.hexdigest() != diff_id:
        os.unlink(partial)
        raise ExportError("layer %s does not unpack to %s" % (os.path.basename(path), diff_id))
    os.replace(partial, target)
    return target


def add_bytes(archive, name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o644
    archive.addfile(info, io.BytesIO(data))


def add_file(archive, name, path):
    info = tarfile.TarInfo(name)
    info.size = os.path.getsize(path)
    info.mode = 0o644
    with open(path, "rb") as handle:
        archive.addfile(info, handle)


def export(args):
    if args.arch not in ARCHITECTURES:
        raise ExportError("unknown architecture %s (x86_64 or aarch64)" % args.arch)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.digest):
        raise ExportError("--digest must be sha256:<64 hex digits>")
    registry, repository, _ = split_image(args.image)
    client = Registry(registry, repository, args.registry_mirror)
    cache = args.cache or tempfile.mkdtemp(prefix="flocks-sandbox-image-")
    os.makedirs(cache, exist_ok=True)

    media_type, body = client.manifest(args.digest, cache)
    manifest = json.loads(body.decode("utf-8"))
    if media_type in INDEX_TYPES or "manifests" in manifest:
        # Pinned by the tag's index: take the image of the architecture out of it.
        digest = platform_digests(manifest).get(args.arch)
        if not digest:
            raise ExportError("%s has no linux/%s image" % (args.digest, ARCHITECTURES[args.arch]))
        media_type, body = client.manifest(digest, cache)
        manifest = json.loads(body.decode("utf-8"))
    else:
        digest = args.digest

    config_descriptor = manifest["config"]
    config_path = client.blob(config_descriptor["digest"], config_descriptor.get("size"), cache)
    with open(config_path, "rb") as handle:
        config_bytes = handle.read()
    config = json.loads(config_bytes.decode("utf-8"))
    if config.get("os") != "linux" or config.get("architecture") != ARCHITECTURES[args.arch]:
        raise ExportError(
            "%s is a %s/%s image, not linux/%s"
            % (digest, config.get("os"), config.get("architecture"), ARCHITECTURES[args.arch])
        )
    diff_ids = (config.get("rootfs") or {}).get("diff_ids") or []
    layers = manifest.get("layers") or []
    if len(diff_ids) != len(layers) or not layers:
        raise ExportError("%s: %d layers but %d diff ids" % (digest, len(layers), len(diff_ids)))

    members = []
    for descriptor, diff_id in zip(layers, diff_ids):
        print("export_image: layer %s (%d bytes)" % (descriptor["digest"][:19], descriptor.get("size") or 0), file=sys.stderr)
        blob = client.blob(descriptor["digest"], descriptor.get("size"), cache)
        members.append((diff_id.split(":", 1)[1] + ".tar", uncompressed_layer(blob, descriptor.get("mediaType"), diff_id, cache)))

    config_name = config_descriptor["digest"].split(":", 1)[1] + ".json"
    index = [{"Config": config_name, "RepoTags": [args.tag], "Layers": [name for name, _ in members]}]
    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    partial = out + ".partial"
    # mtime 0 everywhere: nothing of the build's time or machine goes in (the bytes still depend on
    # the zlib that compresses them, so the archive's own sha256 is recorded, not pinned).
    with open(partial, "wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=6, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as archive:
                for name, path in members:
                    add_file(archive, name, path)
                add_bytes(archive, config_name, config_bytes)
                add_bytes(archive, "manifest.json", json.dumps(index).encode("utf-8"))
    os.replace(partial, out)
    if not args.cache:
        shutil.rmtree(cache, ignore_errors=True)

    result = {
        "ref": args.tag,
        "source": "%s/%s@%s" % (registry, repository, digest),
        "image_id": config_descriptor["digest"],
        "sha256": file_sha256(out).split(":", 1)[1],
        "size": os.path.getsize(out),
    }
    json.dump(result, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--registry-mirror",
        default=os.environ.get("FLOCKS_SANDBOX_REGISTRY_MIRROR") or None,
        help="fetch from this host[/prefix] instead of the image's registry",
    )
    commands = parser.add_subparsers(dest="command")
    commands.required = True
    one = commands.add_parser("resolve", help="the per-architecture digests behind a tag")
    one.add_argument("--image", required=True)
    one.set_defaults(run=resolve)
    two = commands.add_parser("export", help="write the docker load archive of a pinned image")
    two.add_argument("--image", required=True, help="registry/repository, without a tag")
    two.add_argument("--digest", required=True, help="the image's (or its index's) sha256 digest")
    two.add_argument("--arch", required=True, help="x86_64 or aarch64")
    two.add_argument("--tag", required=True, help="the name the loaded image gets, e.g. python:slim")
    two.add_argument("--out", required=True)
    two.add_argument("--cache", help="keeps downloaded blobs and unpacked layers between runs")
    two.set_defaults(run=export)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except ExportError as error:
        print("export_image: %s" % error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
