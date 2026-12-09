"""A saved device secret this node cannot read fails the call and the test, saying which.

A device's passwords and keys live in the ``.secret.json`` of the node that
saved them; the device row, shared through the database, holds only their
placeholders.  On the other node of a two-node deployment a placeholder
resolves to nothing: the tool then reached the device without the password
("Missing configuration: ..."), while the connectivity test still passed.
"""

from __future__ import annotations

import json
import uuid

import pytest

from flocks.tool.credential_context import DeviceSecretsUnreadable, activate_device_credentials
from flocks.tool.device import intake as device_intake
from flocks.tool.device import secrets as device_secrets
from flocks.tool.device.models import DeviceTestRequest, DeviceTestResult
from flocks.tool.registry import Tool, ToolCategory, ToolContext, ToolInfo, ToolRegistry, ToolResult

PLACEHOLDER = "{secret:device_dev-1_password}"


class _FakeSecretManager:
    def __init__(self, values: dict[str, str] | None = None):
        self.store = dict(values or {})

    def get(self, sid: str):
        return self.store.get(sid)

    def set(self, sid: str, value: str) -> None:
        self.store[sid] = value

    def delete(self, sid: str) -> bool:
        return self.store.pop(sid, None) is not None


@pytest.fixture
def no_local_secrets(monkeypatch):
    """This node's .secret.json has none of the device's secrets."""
    manager = _FakeSecretManager()
    monkeypatch.setattr("flocks.security.get_secret_manager", lambda: manager)
    return manager


def test_a_placeholder_that_resolves_to_nothing_is_unreadable(no_local_secrets):
    db_fields = {"base_url": "https://10.0.0.5", "username": "admin", "password": PLACEHOLDER}
    resolved = device_secrets.resolve_for_runtime(db_fields)
    assert device_secrets.unreadable_secret_fields(db_fields, resolved) == ["password"]

    no_local_secrets.set("device_dev-1_password", "s3cret")
    resolved = device_secrets.resolve_for_runtime(db_fields)
    assert device_secrets.unreadable_secret_fields(db_fields, resolved) == []


def test_an_unsaved_value_from_the_form_stands_in_for_the_unreadable_secret(no_local_secrets):
    db_fields = {"password": PLACEHOLDER}
    resolved = device_secrets.resolve_for_runtime(db_fields)
    assert device_secrets.unreadable_secret_fields(db_fields, {**resolved, "password": "typed"}) == []


def test_plain_fields_are_never_unreadable(no_local_secrets):
    db_fields = {"base_url": "", "username": "admin"}
    assert device_secrets.unreadable_secret_fields(db_fields, dict(db_fields)) == []


def _row(fields: dict) -> dict:
    return {
        "id": "dev-1",
        "name": "青藤-生产",
        "storage_key": "qingteng_v3_4_1_66",
        "fields": json.dumps(fields),
        "verify_ssl": 0,
    }


@pytest.fixture
def test_stubs(monkeypatch):
    calls: dict = {"probed": [], "recorded": []}

    async def fake_probe(base_url: str, *, verify_ssl: bool):
        calls["probed"].append(base_url)
        return DeviceTestResult(success=True, message="HTTP 200，延迟 3ms", latency_ms=3)

    async def fake_record(device_id, *, success, message, latency_ms):
        calls["recorded"].append((success, message))

    monkeypatch.setattr(device_intake, "_probe", fake_probe)
    monkeypatch.setattr(device_intake, "record_test_result", fake_record)
    return calls


def _fetching(monkeypatch, row: dict) -> None:
    async def fake_fetch(_device_id: str):
        return row

    monkeypatch.setattr(device_intake, "fetch_device", fake_fetch)


async def test_the_connectivity_test_names_the_secret_this_node_cannot_read(monkeypatch, no_local_secrets, test_stubs):
    _fetching(monkeypatch, _row({"base_url": "https://10.0.0.5", "username": "admin", "password": PLACEHOLDER}))

    result = await device_intake.test_device("dev-1")

    assert not result.success
    assert "青藤-生产" in result.message and "password" in result.message
    assert ".secret.json" in result.message
    assert test_stubs["probed"] == []
    assert test_stubs["recorded"] == [(False, result.message)]


# A password typed into the form, including one that happens to hold three
# asterisks; a masked preview has a three-character head only for sk-/pk- keys.
@pytest.mark.parametrize("typed", ("typed", "Ab9***1234"))
async def test_the_connectivity_test_probes_once_the_secret_is_typed_again(monkeypatch, no_local_secrets, test_stubs, typed):
    _fetching(monkeypatch, _row({"base_url": "https://10.0.0.5", "password": PLACEHOLDER}))

    result = await device_intake.test_device("dev-1", DeviceTestRequest(fields={"password": typed}))

    assert result.success
    assert test_stubs["probed"] == ["https://10.0.0.5"]


async def test_the_connectivity_test_probes_a_device_whose_secrets_are_here(monkeypatch, no_local_secrets, test_stubs):
    no_local_secrets.set("device_dev-1_password", "s3cret")
    _fetching(monkeypatch, _row({"base_url": "https://10.0.0.5", "password": PLACEHOLDER}))

    result = await device_intake.test_device("dev-1")

    assert result.success
    assert test_stubs["probed"] == ["https://10.0.0.5"]



@pytest.mark.parametrize("draft", ("Pa***word", "sk-***word", "***", "   "))
async def test_the_other_nodes_masked_preview_is_not_a_value_to_test_with(monkeypatch, no_local_secrets, test_stubs, draft):
    # The form was filled from the node that has the secret: the password field
    # holds that node's masked preview (or nothing typed), not a password.
    _fetching(monkeypatch, _row({"base_url": "https://10.0.0.5", "password": PLACEHOLDER}))

    result = await device_intake.test_device("dev-1", DeviceTestRequest(fields={"password": draft}))

    assert not result.success
    assert "password" in result.message
    assert test_stubs["probed"] == []
    assert test_stubs["recorded"] == [(False, result.message)]


async def test_a_device_addressed_by_region_names_the_key_this_node_cannot_read(monkeypatch, no_local_secrets, test_stubs):
    # Huawei Cloud WAF has no address field: its tools build the endpoint from the region.
    no_local_secrets.set("device_dev-1_sk", "local-sk")
    _fetching(monkeypatch, _row({
        "region": "cn-north-4", "project_id": "p-1",
        "ak": "{secret:device_dev-1_ak}", "sk": "{secret:device_dev-1_sk}",
    }))

    result = await device_intake.test_device("dev-1")

    assert not result.success
    assert "ak" in result.message and ".secret.json" in result.message
    assert test_stubs["probed"] == []
    assert test_stubs["recorded"] == [(False, result.message)]

def _credentials(unreadable: list[str]) -> dict:
    return {
        "id": "dev-1",
        "name": "青藤-生产",
        "storage_key": "qingteng_v3_4_1_66",
        "service_id": "qingteng",
        "verify_ssl": False,
        "fields": {"base_url": "https://10.0.0.5", "username": "admin", "password": ""},
        "unreadable_secrets": unreadable,
    }


async def test_activating_a_device_whose_secret_is_unreadable_fails_saying_which(monkeypatch):
    async def fake_credentials(_device_id: str):
        return _credentials(["password"])

    monkeypatch.setattr("flocks.tool.device.store.get_device_credentials", fake_credentials)

    with pytest.raises(DeviceSecretsUnreadable) as caught:
        async with activate_device_credentials("dev-1"):
            pytest.fail("the device must not be called without its password")
    assert "青藤-生产" in str(caught.value) and "password" in str(caught.value)


async def test_a_store_without_the_unreadable_list_activates_as_before(monkeypatch):
    # An edition whose store does not report unreadable secrets yet.
    async def fake_credentials(_device_id: str):
        creds = _credentials([])
        del creds["unreadable_secrets"]
        return creds

    monkeypatch.setattr("flocks.tool.device.store.get_device_credentials", fake_credentials)

    async with activate_device_credentials("dev-1") as active:
        assert active is True


async def test_the_tool_call_fails_with_the_message_and_never_reaches_the_device(monkeypatch):
    reached = []

    async def handler(_ctx: ToolContext, **_kwargs) -> ToolResult:
        reached.append(True)
        return ToolResult(success=False, error="Missing configuration: base_url, username, password")

    tool = Tool(
        info=ToolInfo(
            name="qingteng_assets",
            description="stub",
            category=ToolCategory.CUSTOM,
            enabled=True,
            source="device",
            provider="qingteng_v3_4_1_66",
        ),
        handler=handler,
    )
    device_id = str(uuid.uuid4())

    async def resolve_target(cls, *, storage_key, requested_device_id):
        return device_id, None

    async def fake_credentials(_device_id: str):
        return _credentials(["password"])

    async def no_override(_device_id, _tool_name):
        return None

    monkeypatch.setattr(ToolRegistry, "get", classmethod(lambda cls, _name: tool))
    monkeypatch.setattr(ToolRegistry, "_resolve_device_target", classmethod(resolve_target))
    monkeypatch.setattr("flocks.tool.device.store.get_device_credentials", fake_credentials)
    monkeypatch.setattr("flocks.tool.device.store.get_device_tool_enabled", no_override)

    result = await ToolRegistry.execute("qingteng_assets", device_id=device_id)

    assert not result.success
    assert "password" in (result.error or "") and ".secret.json" in (result.error or "")
    assert reached == []


@pytest.fixture
async def device_db(tmp_path, monkeypatch):
    from flocks.config.config import Config
    from flocks.storage.storage import Storage
    import flocks.tool.device.models  # noqa: F401 - registers the device tables

    data_dir = tmp_path / "flocks_data"
    data_dir.mkdir()
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(data_dir))
    Config._global_config = None
    Config._cached_config = None
    Storage._db_path = None
    Storage._initialized = False
    await Storage.init()
    yield


async def test_the_store_reports_the_secrets_this_node_cannot_read(device_db, no_local_secrets):
    from flocks.tool.device.models import DEFAULT_GROUP_ID
    from flocks.tool.device.store import ensure_default_group, get_device_credentials, insert_device

    await ensure_default_group()
    group_id = DEFAULT_GROUP_ID
    device_id = str(uuid.uuid4())
    placeholder = f"{{secret:device_{device_id}_password}}"
    await insert_device(
        device_id=device_id,
        group_id=group_id,
        name="青藤-生产",
        storage_key="qingteng_v3_4_1_66",
        service_id="qingteng",
        enabled=True,
        verify_ssl=False,
        db_fields={"base_url": "https://10.0.0.5", "username": "admin", "password": placeholder},
    )

    creds = await get_device_credentials(device_id)
    assert creds["unreadable_secrets"] == ["password"]
    assert creds["fields"]["password"] == ""

    no_local_secrets.set(f"device_{device_id}_password", "s3cret")
    creds = await get_device_credentials(device_id)
    assert creds["unreadable_secrets"] == []
    assert creds["fields"]["password"] == "s3cret"
