"""packaging/linux/sandbox/export_image.py: a pinned image from its registry as a `docker load` archive."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import tarfile
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "packaging" / "linux" / "sandbox" / "export_image.py"
spec = importlib.util.spec_from_file_location("sandbox_export_image", SCRIPT)
export_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export_image)

OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
GZIP_LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"


def digest_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def layer_tar(files: dict[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return raw.getvalue()


class Response(io.BytesIO):
    def __init__(self, body: bytes, content_type: str = "application/octet-stream") -> None:
        super().__init__(body)
        self.headers = Message()
        self.headers["Content-Type"] = content_type

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False


class FakeRegistry:
    """One image of one architecture behind a tag, served the way a registry that negotiates by
    type does: a manifest is only given to a request that says it accepts its type."""

    def __init__(self, architecture: str = "arm64", *, strict_accept: bool = True, needs_token: bool = False) -> None:
        self.layers = [layer_tar({"hello.txt": b"hello\n"}), layer_tar({"bin/tool": b"#!/bin/sh\n"})]
        self.blobs: dict[str, bytes] = {}
        compressed = []
        for layer in self.layers:
            data = gzip.compress(layer, mtime=0)
            self.blobs[digest_of(data)] = data
            compressed.append(data)
        config = json.dumps({
            "os": "linux", "architecture": architecture,
            "rootfs": {"type": "layers", "diff_ids": [digest_of(layer) for layer in self.layers]},
        }).encode()
        self.config_digest = digest_of(config)
        self.blobs[self.config_digest] = config
        manifest = json.dumps({
            "schemaVersion": 2, "mediaType": OCI_MANIFEST,
            "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": self.config_digest, "size": len(config)},
            "layers": [{"mediaType": GZIP_LAYER, "digest": digest_of(data), "size": len(data)} for data in compressed],
        }).encode()
        self.manifest_digest = digest_of(manifest)
        index = json.dumps({
            "schemaVersion": 2, "mediaType": OCI_INDEX,
            "manifests": [
                {"mediaType": OCI_MANIFEST, "digest": self.manifest_digest, "platform": {"os": "linux", "architecture": architecture}},
                {"mediaType": OCI_MANIFEST, "digest": "sha256:" + "0" * 64, "platform": {"os": "unknown", "architecture": "unknown"}},
            ],
        }).encode()
        self.index_digest = digest_of(index)
        self.manifests = {self.manifest_digest: (OCI_MANIFEST, manifest), self.index_digest: (OCI_INDEX, index), "slim": (OCI_INDEX, index)}
        self.strict_accept = strict_accept
        self.needs_token = needs_token
        self.requests: list = []

    def urlopen(self, request, timeout=None):
        url = request if isinstance(request, str) else request.full_url
        self.requests.append(request)
        if url.startswith("https://auth.example/token"):
            return Response(json.dumps({"token": "t0ken"}).encode(), "application/json")
        if self.needs_token and request.get_header("Authorization") != "Bearer t0ken":
            headers = Message()
            headers["WWW-Authenticate"] = 'Bearer realm="https://auth.example/token",service="registry.example",scope="repository:library/python:pull"'
            raise urllib.error.HTTPError(url, 401, "Unauthorized", headers, None)
        kind, _, reference = url.split("/v2/library/python/", 1)[1].partition("/")
        if kind == "manifests":
            media_type, body = self.manifests[reference]
            accepted = [part.strip() for part in (request.get_header("Accept") or "").split(",")]
            if self.strict_accept and media_type not in accepted:
                raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
            return Response(body, media_type)
        return Response(self.blobs[reference])


@pytest.fixture
def registry(monkeypatch):
    fake = FakeRegistry()
    monkeypatch.setattr(export_image.urllib.request, "urlopen", fake.urlopen)
    return fake


def run(*args: str) -> int:
    return export_image.main(list(args))


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        ("python:slim", ("docker.io", "library/python", "slim")),
        ("docker.io/library/python", ("docker.io", "library/python", None)),
        ("index.docker.io/acme/tool:1", ("docker.io", "acme/tool", "1")),
        ("registry.local:5000/team/img:2", ("registry.local:5000", "team/img", "2")),
        ("localhost/img", ("localhost", "img", None)),
    ],
)
def test_split_image(image, expected):
    assert export_image.split_image(image) == expected


def test_every_accepted_type_is_sent_in_one_header(registry):
    """add_header keeps only the last header of a name: sent one by one, only a Docker manifest
    list was asked for and a registry that negotiates by type refused the OCI image."""
    client = export_image.Registry("docker.io", "library/python")
    media_type, _ = client.manifest(registry.manifest_digest)

    assert media_type == OCI_MANIFEST
    accepted = [part.strip() for part in registry.requests[0].get_header("Accept").split(",")]
    assert set(accepted) == set(export_image.MANIFEST_TYPES + export_image.INDEX_TYPES)
    assert len(accepted) == 4


def test_export_writes_an_archive_docker_load_takes(registry, tmp_path, capsys):
    out = tmp_path / "out" / "python-slim.tar.gz"
    cache = tmp_path / "cache"

    assert run("export", "--image", "docker.io/library/python", "--digest", registry.manifest_digest,
               "--arch", "aarch64", "--tag", "python:slim", "--out", str(out), "--cache", str(cache)) == 0

    record = json.loads(capsys.readouterr().out)
    assert record["ref"] == "python:slim"
    assert record["source"] == f"docker.io/library/python@{registry.manifest_digest}"
    assert record["image_id"] == registry.config_digest
    assert record["sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    with tarfile.open(out) as archive:
        index = json.load(archive.extractfile("manifest.json"))
        assert index[0]["RepoTags"] == ["python:slim"]
        assert index[0]["Config"] == registry.config_digest.split(":")[1] + ".json"
        # The layers as `docker load` wants them: uncompressed, each the diff id it is named after.
        assert len(index[0]["Layers"]) == 2
        for name, layer in zip(index[0]["Layers"], registry.layers):
            data = archive.extractfile(name).read()
            assert data == layer
            assert name == hashlib.sha256(data).hexdigest() + ".tar"
        assert archive.extractfile(index[0]["Config"]).read() == registry.blobs[registry.config_digest]

    # With the cache warm the same export needs no registry at all.
    registry.requests.clear()
    again = tmp_path / "again.tar.gz"
    assert run("export", "--image", "docker.io/library/python", "--digest", registry.manifest_digest,
               "--arch", "aarch64", "--tag", "python:slim", "--out", str(again), "--cache", str(cache)) == 0
    assert registry.requests == []
    assert again.read_bytes() == out.read_bytes()


def test_export_takes_the_architecture_out_of_a_pinned_index(registry, tmp_path, capsys):
    out = tmp_path / "python-slim.tar.gz"
    assert run("export", "--image", "docker.io/library/python", "--digest", registry.index_digest,
               "--arch", "aarch64", "--tag", "python:slim", "--out", str(out)) == 0
    assert json.loads(capsys.readouterr().out)["source"].endswith(registry.manifest_digest)


def test_export_refuses_an_image_of_another_architecture(registry, tmp_path, capsys):
    out = tmp_path / "python-slim.tar.gz"
    assert run("export", "--image", "docker.io/library/python", "--digest", registry.manifest_digest,
               "--arch", "x86_64", "--tag", "python:slim", "--out", str(out)) == 1
    assert "is a linux/arm64 image, not linux/amd64" in capsys.readouterr().err
    assert not out.exists()


def test_export_refuses_what_does_not_match_the_pin(registry, tmp_path, capsys):
    out = tmp_path / "python-slim.tar.gz"
    # A manifest other than the one asked for.
    wrong = "sha256:" + "1" * 64
    registry.manifests[wrong] = registry.manifests[registry.manifest_digest]
    assert run("export", "--image", "docker.io/library/python", "--digest", wrong,
               "--arch", "aarch64", "--tag", "python:slim", "--out", str(out)) == 1
    assert "is not " + wrong in capsys.readouterr().err

    # A layer that arrives damaged.
    layer_digest = next(d for d in registry.blobs if d != registry.config_digest)
    registry.blobs[layer_digest] = registry.blobs[layer_digest][:-3] + b"xyz"
    assert run("export", "--image", "docker.io/library/python", "--digest", registry.manifest_digest,
               "--arch", "aarch64", "--tag", "python:slim", "--out", str(out)) == 1
    assert "arrived damaged" in capsys.readouterr().err
    assert not out.exists()

    assert run("export", "--image", "docker.io/library/python", "--digest", "slim",
               "--arch", "aarch64", "--tag", "python:slim", "--out", str(out)) == 1
    assert "--digest must be sha256" in capsys.readouterr().err


def test_resolve_prints_the_digests_to_pin(registry, capsys):
    assert run("resolve", "--image", "docker.io/library/python:slim") == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["digest"] == {"aarch64": registry.manifest_digest}
    assert answer["index"] == registry.index_digest


def test_a_registry_that_wants_a_token_is_asked_once_and_the_request_repeated(monkeypatch):
    fake = FakeRegistry(needs_token=True)
    monkeypatch.setattr(export_image.urllib.request, "urlopen", fake.urlopen)

    client = export_image.Registry("docker.io", "library/python")
    media_type, _ = client.manifest(fake.manifest_digest)

    assert media_type == OCI_MANIFEST
    urls = [r if isinstance(r, str) else r.full_url for r in fake.requests]
    assert urls[1] == "https://auth.example/token?service=registry.example&scope=repository%3Alibrary%2Fpython%3Apull"
    assert fake.requests[2].get_header("Authorization") == "Bearer t0ken"
    assert len(urls) == 3


def test_a_mirror_takes_the_place_of_the_registry_host(registry):
    client = export_image.Registry("docker.io", "library/python", "https://mirror.example/dockerhub/")
    assert (client.host, client.repository) == ("mirror.example", "dockerhub/library/python")
    assert export_image.Registry("docker.io", "library/python").host == "registry-1.docker.io"
