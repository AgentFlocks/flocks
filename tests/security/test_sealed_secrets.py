"""Values of .secret.json kept sealed by an installed codec (flocks.security.sealed)."""

import json

import pytest

from flocks.security import sealed
from flocks.security.secrets import SecretManager, recording_secret_changes


class FakeCodec:
    """Seals by reversing; counts what it is asked."""

    def __init__(self, *, seals=True, opens=True):
        self.seals = seals
        self.opens = opens
        self.open_calls = []
        self.seal_calls = []

    def seal(self, values):
        self.seal_calls.append(list(values))
        if not self.seals:
            return None
        return [sealed.SEALED_PREFIX + v[::-1] for v in values]

    def open(self, values):
        self.open_calls.append(list(values))
        if not self.opens:
            return [None for _ in values]
        return [v[len(sealed.SEALED_PREFIX):][::-1] for v in values]


@pytest.fixture(autouse=True)
def _no_codec():
    sealed.register_secret_codec(None)
    yield
    sealed._reset_for_tests()


@pytest.fixture
def path(tmp_path):
    path = tmp_path / ".secret.json"
    path.write_text("{}")
    return path


def _file(path):
    return json.loads(path.read_text())


def test_without_a_codec_values_are_kept_and_read_as_they_are(path):
    manager = SecretManager(path)
    manager.set("anthropic_llm_key", "sk-plain")
    assert _file(path) == {"anthropic_llm_key": "sk-plain"}
    assert manager.get("anthropic_llm_key") == "sk-plain"
    assert manager.seal_plaintext() == 0


def test_without_a_codec_a_sealed_value_reads_as_unset(path):
    path.write_text(json.dumps({"k": sealed.SEALED_PREFIX + "abc", "p": "plain"}))
    manager = SecretManager(path)
    assert manager.get("k") is None
    assert manager.get("p") == "plain"
    assert manager.has("k")


def test_a_codec_that_seals_keeps_the_file_sealed_and_reads_open(path):
    codec = FakeCodec()
    sealed.register_secret_codec(codec)
    manager = SecretManager(path)
    manager.set("anthropic_llm_key", "sk-secret")
    stored = _file(path)["anthropic_llm_key"]
    assert stored.startswith(sealed.SEALED_PREFIX)
    assert "sk-secret" not in path.read_text()
    assert manager.get("anthropic_llm_key") == "sk-secret"
    # What was just sealed is known: reading it asks nothing.
    assert codec.open_calls == []


def test_a_codec_that_declines_leaves_the_value_as_it_is(path):
    sealed.register_secret_codec(FakeCodec(seals=False))
    manager = SecretManager(path)
    manager.set("k", "plain")
    assert _file(path) == {"k": "plain"}
    assert manager.seal_plaintext() == 0
    assert _file(path) == {"k": "plain"}


def test_seal_plaintext_seals_what_is_still_plain(path):
    path.write_text(json.dumps({"a": "one", "b": "two", "empty": "", "done": sealed.SEALED_PREFIX + "eerht"}))
    codec = FakeCodec()
    sealed.register_secret_codec(codec)
    manager = SecretManager(path)
    assert manager.seal_plaintext() == 2
    data = _file(path)
    assert data["a"].startswith(sealed.SEALED_PREFIX) and data["b"].startswith(sealed.SEALED_PREFIX)
    assert data["empty"] == ""
    assert codec.seal_calls == [["one", "two"]]
    assert [manager.get(k) for k in ("a", "b", "done")] == ["one", "two", "three"]
    assert manager.seal_plaintext() == 0


def test_reading_one_sealed_value_opens_the_others_in_the_same_call(path):
    codec = FakeCodec()
    path.write_text(json.dumps({k: sealed.SEALED_PREFIX + v[::-1] for k, v in {"a": "1", "b": "22", "c": "333"}.items()}))
    sealed.register_secret_codec(codec)
    manager = SecretManager(path)
    assert manager.get("a") == "1"
    assert manager.get("b") == "22"
    assert manager.get("c") == "333"
    assert len(codec.open_calls) == 1


def test_a_value_that_does_not_open_is_not_asked_for_on_every_read(path):
    codec = FakeCodec(opens=False)
    path.write_text(json.dumps({"k": sealed.SEALED_PREFIX + "x"}))
    sealed.register_secret_codec(codec)
    manager = SecretManager(path)
    assert manager.get("k") is None
    assert manager.get("k") is None
    assert len(codec.open_calls) == 1


def test_reverting_takes_back_a_write_sealed_since(path):
    path.write_text(json.dumps({"k": "old"}))
    manager = SecretManager(path)
    with recording_secret_changes() as changes:
        manager.set("k", "new")
    # Sealed after the write, before the operation fails.
    sealed.register_secret_codec(FakeCodec())
    assert manager.seal_plaintext() == 1
    assert changes.revert() == []
    assert _file(path) == {"k": "old"}


def test_config_references_resolve_to_the_opened_value(tmp_path, monkeypatch):
    from flocks.config.config import Config
    import flocks.security.secrets as secrets_module

    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setenv("FLOCKS_CONFIG_DIR", str(directory))
    monkeypatch.setattr(Config, "_global_config", None)
    monkeypatch.setattr(secrets_module, "_secret_manager", None)
    sealed.register_secret_codec(FakeCodec())
    (directory / ".secret.json").write_text(json.dumps({"channel_feishu_appSecret": sealed.SEALED_PREFIX + "terces"}))
    assert Config.replace_secret_refs('{"appSecret": "{secret:channel_feishu_appSecret}"}') == '{"appSecret": "secret"}'


def test_the_api_token_clients_read_from_the_file_stays_as_written(path):
    # The TUI's SDK reads server_api_token from .secret.json itself.
    codec = FakeCodec()
    sealed.register_secret_codec(codec)
    manager = SecretManager(secret_file=path)
    manager.set("server_api_token", "tok-123")
    manager.set("openai_llm_key", "sk-1")
    assert _file(path)["server_api_token"] == "tok-123"
    path.write_text(json.dumps({**_file(path), "openai_llm_key": "sk-1"}))
    assert manager.seal_plaintext() == 1
    assert _file(path)["server_api_token"] == "tok-123"
    assert sealed.is_sealed(_file(path)["openai_llm_key"])
