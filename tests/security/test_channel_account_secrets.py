"""The secrets of a channel's accounts leave flocks.json like the channel's own."""

import json

import pytest

from flocks.config.config import Config
from flocks.security import channel_secrets
from flocks.security import sealed


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    import flocks.security.secrets as secrets_module

    home = tmp_path / "home"
    directory = home / ".flocks" / "config"
    directory.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FLOCKS_CONFIG_DIR", str(directory))
    monkeypatch.delenv("FLOCKS_ROOT", raising=False)
    monkeypatch.setattr(Config, "_global_config", None)
    monkeypatch.setattr(Config, "_cached_config", None)
    monkeypatch.setattr(secrets_module, "_secret_manager", None)
    sealed.register_secret_codec(None)
    yield directory
    sealed._reset_for_tests()
    Config._global_config = None
    Config._cached_config = None


FEISHU = {
    "enabled": True,
    "appId": "cli_main",
    "appSecret": "MAIN-SECRET",
    "accounts": {
        "account_2": {
            "enabled": True,
            "appId": "cli_second",
            "appSecret": "SECOND-SECRET",
            "encryptKey": "SECOND-ENCRYPT",
            "verificationToken": "",
        },
        "account_3": {"appSecret": "{secret:kept_as_written}", "encryptKey": "{env:FEISHU_KEY}"},
    },
}


def _secrets(config_dir):
    return json.loads((config_dir / ".secret.json").read_text())


def test_extract_takes_the_accounts_secrets_too(config_dir):
    result = channel_secrets.extract_channel_secrets({"feishu": json.loads(json.dumps(FEISHU))})
    feishu = result["feishu"]
    assert feishu["appSecret"] == "{secret:channel_feishu_appSecret}"
    second = feishu["accounts"]["account_2"]
    assert second["appSecret"] == "{secret:channel_feishu_account_account_2_appSecret}"
    assert second["encryptKey"] == "{secret:channel_feishu_account_account_2_encryptKey}"
    assert second["appId"] == "cli_second" and second["verificationToken"] == ""
    assert feishu["accounts"]["account_3"] == FEISHU["accounts"]["account_3"]
    assert _secrets(config_dir) == {
        "channel_feishu_appSecret": "MAIN-SECRET",
        "channel_feishu_account_account_2_appSecret": "SECOND-SECRET",
        "channel_feishu_account_account_2_encryptKey": "SECOND-ENCRYPT",
    }


def test_an_account_id_that_cannot_name_a_secret_is_left_alone(config_dir):
    result = channel_secrets.extract_channel_secrets(
        {"feishu": {"accounts": {"bad}id": {"appSecret": "X"}, 'q"uote': {"appSecret": "Y"}}}}
    )
    assert result["feishu"]["accounts"] == {"bad}id": {"appSecret": "X"}, 'q"uote': {"appSecret": "Y"}}


@pytest.mark.asyncio
async def test_migration_moves_plaintext_left_in_flocks_json(config_dir):
    (config_dir / "flocks.json").write_text(json.dumps({"channels": {"feishu": FEISHU}, "model": "a/b"}))
    assert await channel_secrets.migrate_plaintext_channel_secrets() == 3
    stored = json.loads((config_dir / "flocks.json").read_text())
    assert "SECRET" not in json.dumps(stored) and "ENCRYPT" not in json.dumps(stored)
    assert stored["model"] == "a/b"
    second = stored["channels"]["feishu"]["accounts"]["account_2"]
    assert second["appSecret"] == "{secret:channel_feishu_account_account_2_appSecret}"
    assert _secrets(config_dir)["channel_feishu_account_account_2_encryptKey"] == "SECOND-ENCRYPT"
    # Nothing left to move the next time.
    assert await channel_secrets.migrate_plaintext_channel_secrets() == 0


@pytest.mark.asyncio
async def test_migrated_references_resolve_where_they_stand(config_dir):
    (config_dir / "flocks.json").write_text(json.dumps({"channels": {"feishu": FEISHU}}))
    await channel_secrets.migrate_plaintext_channel_secrets()
    Config._cached_config = None
    config = await Config.get()
    feishu = config.model_dump(by_alias=True, exclude_none=True, mode="json")["channels"]["feishu"]
    assert feishu["appSecret"] == "MAIN-SECRET"
    assert feishu["accounts"]["account_2"]["appSecret"] == "SECOND-SECRET"
    assert feishu["accounts"]["account_2"]["encryptKey"] == "SECOND-ENCRYPT"


@pytest.mark.asyncio
async def test_migration_without_a_config_file_does_nothing(config_dir):
    assert await channel_secrets.migrate_plaintext_channel_secrets() == 0
    assert not (config_dir / "flocks.json").exists()


def test_a_value_holding_a_reference_within_it_is_left_alone(config_dir, monkeypatch):
    monkeypatch.setenv("TG_SUFFIX", "tail")
    channels = {"telegram": {"accounts": {"a": {"botToken": "123456:{env:TG_SUFFIX}"}, "b": {"botToken": "1:{secret:x}"}}}}
    result = channel_secrets.extract_channel_secrets(json.loads(json.dumps(channels)))
    assert result == channels
    assert not (config_dir / ".secret.json").exists() or _secrets(config_dir) == {}


def test_a_trailing_newline_does_not_make_an_account_id(config_dir):
    result = channel_secrets.extract_channel_secrets({"feishu": {"accounts": {"alpha\n": {"appSecret": "X"}}}})
    assert result["feishu"]["accounts"]["alpha\n"] == {"appSecret": "X"}


def test_a_new_account_taking_a_renamed_ones_name_gets_a_secret_of_its_own(config_dir):
    # "sales" was renamed "sales-east", which kept the reference it had; a new
    # "sales" is then saved with its own secret.
    old_ref = "{secret:channel_feishu_account_sales_appSecret}"
    (config_dir / ".secret.json").write_text(json.dumps({"channel_feishu_account_sales_appSecret": "test-a"}))
    payload = {"feishu": {"accounts": {"sales-east": {"appSecret": old_ref}, "sales": {"appSecret": "test-b"}}}}
    changed = {"feishu": {"accounts": {"sales": {"appSecret": "test-b"}}}}
    result = channel_secrets.extract_channel_secrets(changed, in_use=channel_secrets.referenced_secret_ids(payload))
    assert result["feishu"]["accounts"]["sales"]["appSecret"] == "{secret:channel_feishu_account_sales_appSecret_2}"
    assert _secrets(config_dir) == {
        "channel_feishu_account_sales_appSecret": "test-a",
        "channel_feishu_account_sales_appSecret_2": "test-b",
    }


@pytest.mark.asyncio
async def test_migration_works_on_the_file_the_channel_page_saves_and_keeps_its_references(config_dir, monkeypatch):
    monkeypatch.setenv("FLOCKS_TEST_PORT", "5160")
    monkeypatch.setenv("TG_SUFFIX", "tail")
    text = (
        '{\n  "port": {env:FLOCKS_TEST_PORT},\n  "channels": {"feishu": {"accounts": {"a": {"appSecret": "PLAIN"}}},'
        ' "telegram": {"accounts": {"t": {"botToken": "123456:{env:TG_SUFFIX}"}}}}\n}\n'
    )
    (config_dir / "flocks.json").write_text(text)
    (config_dir / "flocks.jsonc").write_text('{"theme": "dark"}')
    assert await channel_secrets.migrate_plaintext_channel_secrets() == 1
    written = (config_dir / "flocks.json").read_text()
    assert "PLAIN" not in written and "{env:FLOCKS_TEST_PORT}" in written and "123456:{env:TG_SUFFIX}" in written
    assert (config_dir / "flocks.jsonc").read_text() == '{"theme": "dark"}'
    Config._cached_config = None
    config = (await Config.get()).model_dump(by_alias=True, exclude_none=True, mode="json")
    assert config["port"] == 5160
    assert config["channels"]["feishu"]["accounts"]["a"]["appSecret"] == "PLAIN"
    assert config["channels"]["telegram"]["accounts"]["t"]["botToken"] == "123456:tail"
    assert await channel_secrets.migrate_plaintext_channel_secrets() == 0
