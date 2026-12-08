"""The reasoning-effort choice the model settings page shows (INC-A6754F06).

flocks.json is real (an isolated config dir) and so is the model catalog:
openai/gpt-5.4 maps low, medium, high and xhigh to provider values,
moonshot/kimi-k3 low, high and max, deepseek/deepseek-v4-pro high, xhigh and max.
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flocks.auth.context import AuthUser
from flocks.config.config import Config
from flocks.provider import options as provider_options
from flocks.server.routes import model as model_routes

GPT_LEVELS = ["low", "medium", "high", "xhigh"]


@pytest.fixture
def write_config(tmp_path, monkeypatch):
    config_dir = tmp_path / "home" / ".flocks" / "config"
    config_dir.mkdir(parents=True)
    monkeypatch.setenv("FLOCKS_CONFIG_DIR", str(config_dir))

    def write(data: dict) -> None:
        (config_dir / "flocks.json").write_text(json.dumps(data), encoding="utf-8")
        Config._global_config = None
        Config._cached_config = None

    write({})
    yield write
    Config._global_config = None
    Config._cached_config = None


def describe(provider_id: str = "openai", model_id: str = "gpt-5.4"):
    return provider_options.describe_reasoning_effort(provider_id, model_id)


def choice(**changes):
    shown = {
        "levels": GPT_LEVELS, "configured": None, "default": "high", "effective": "high",
        "applies_when_off": False, "pinned_by_extra_body": False, "extra_body_effort": None,
        "reasoning_off": False,
    }
    shown.update(changes)
    return shown


def request_effort() -> str | None:
    return provider_options.build_provider_options("openai", "gpt-5.4", resolve_max_tokens=False).get("reasoningEffort")


def test_lists_the_models_levels_and_follows_the_global_default(write_config):
    write_config({"default_models": {"default_parameters": {"reasoning_effort": "medium"}}})
    assert describe() == choice(default="medium", effective="medium")
    assert request_effort() == "medium"


def test_without_a_global_default_requests_use_high(write_config):
    write_config({})
    assert describe() == choice()
    assert request_effort() == "high"


def test_model_can_disable_thinking_when_enabled_by_default(write_config):
    write_config({
        "default_models": {"default_parameters": {"enable_thinking": True}},
        "model_settings": {"openai/gpt-5.4": {"default_parameters": {"enable_thinking": False}}},
    })
    assert request_effort() is None


def test_model_thinking_override_wins_over_global_disable(write_config):
    write_config({"default_models": {"default_parameters": {"enable_thinking": False}}})
    assert request_effort() is None

    write_config({
        "default_models": {"default_parameters": {"enable_thinking": False}},
        "model_settings": {"openai/gpt-5.4": {"default_parameters": {"enable_thinking": True}}},
    })
    assert request_effort() == "high"


def test_default_thinking_respects_unknown_compatible_gateways(write_config):
    write_config({"default_models": {"default_parameters": {"enable_thinking": True}}})
    assert provider_options.build_provider_options(
        "openai-compatible", "custom-chat", resolve_max_tokens=False,
    ) == {}


def test_a_global_default_the_model_lacks_shows_the_level_requests_use(write_config):
    write_config({"default_models": {"default_parameters": {"reasoning_effort": "max"}}})
    choice = describe()
    assert (choice["default"], choice["effective"]) == ("xhigh", "xhigh")
    assert request_effort() == "xhigh"


def test_the_models_own_setting_wins_and_reaches_requests(write_config):
    write_config({
        "default_models": {"default_parameters": {"reasoning_effort": "high"}},
        "model_settings": {"openai/gpt-5.4": {"default_parameters": {"reasoning_effort": "low"}}},
    })
    assert describe() == choice(configured="low", effective="low")
    assert request_effort() == "low"


def test_an_own_setting_the_model_lacks_shows_where_it_lands(write_config):
    write_config({"model_settings": {"openai/gpt-5.4": {"default_parameters": {"reasoning_effort": "Minimal"}}}})
    choice = describe()
    assert (choice["configured"], choice["effective"]) == ("minimal", "low")
    assert request_effort() == "low"


def test_an_extra_body_effort_the_connection_does_not_send_is_not_reported(write_config):
    # OpenAI's own connection sends reasoningEffort and leaves extra_body out.
    write_config({"model_settings": {"openai/gpt-5.4": {"default_parameters": {
        "reasoning_effort": "low", "extra_body": {"reasoning_effort": "Max", "seed": 1},
    }}}})
    assert describe() == choice(configured="low", effective="low")
    assert request_effort() == "low"


def kimi_request() -> dict:
    return provider_options.build_provider_options("moonshot", "kimi-k3", resolve_max_tokens=False)


def test_an_extra_body_effort_that_every_request_sends_is_shown_as_fixed(write_config):
    write_config({"model_settings": {"moonshot/kimi-k3": {"default_parameters": {
        "reasoning_effort": "low", "extra_body": {"reasoning_effort": "max"},
    }}}})
    assert describe("moonshot", "kimi-k3") == choice(
        levels=["low", "high", "max"], configured="low", effective=None,
        pinned_by_extra_body=True, extra_body_effort="max",
    )
    assert kimi_request()["extra_body"]["reasoning_effort"] == "max"


def test_an_empty_extra_body_effort_that_requests_send_is_shown_as_fixed(write_config):
    write_config({"model_settings": {"deepseek/deepseek-v4-pro": {"default_parameters": {
        "extra_body": {"reasoning_effort": None},
    }}}})
    assert describe("deepseek", "deepseek-v4-pro") == choice(
        levels=["high", "xhigh", "max"], effective=None, pinned_by_extra_body=True,
    )
    request = provider_options.build_provider_options("deepseek", "deepseek-v4-pro", resolve_max_tokens=False)
    assert request["extra_body"]["reasoning_effort"] is None


def test_a_model_that_sends_the_level_with_reasoning_off_says_so(write_config):
    # Kimi K3 always reasons: the switch off still sends the level.
    write_config({"model_settings": {"moonshot/kimi-k3": {"default_parameters": {
        "enable_thinking": False, "reasoning_effort": "low",
    }}}})
    assert describe("moonshot", "kimi-k3") == choice(
        levels=["low", "high", "max"], configured="low", effective="low", applies_when_off=True,
        reasoning_off=True,
    )
    assert kimi_request()["extra_body"]["reasoning_effort"] == "low"


def test_probing_leaves_requests_on_the_configured_level(write_config):
    write_config({"model_settings": {"openai/gpt-5.4": {"default_parameters": {"reasoning_effort": "medium"}}}})
    describe()
    assert request_effort() == "medium"


def test_a_mapping_with_a_blank_level_still_maps_as_before(monkeypatch):
    monkeypatch.setattr(provider_options, "_get_reasoning_effort_map", lambda *_args: {"": "high"})
    assert provider_options._map_reasoning_effort("custom", "blank-level", None) == "high"


def test_a_connection_that_sends_the_same_request_for_every_level_offers_no_choice(write_config, monkeypatch):
    # A generic gateway sends only the on/off switch: a level mapped for it changes nothing.
    write_config({})
    monkeypatch.setattr(provider_options, "_get_reasoning_effort_map", lambda *_args: {"low": "low", "high": "high"})
    assert describe("openai-compatible", "gpt-5.4") is None


def test_an_extra_body_effort_is_shown_as_requests_send_it(write_config):
    for value, shown in ((" MAX ", " MAX "), (2, "2")):
        write_config({"model_settings": {"deepseek/deepseek-v4-pro": {"default_parameters": {
            "extra_body": {"reasoning_effort": value},
        }}}})
        choice_shown = describe("deepseek", "deepseek-v4-pro")
        assert (choice_shown["pinned_by_extra_body"], choice_shown["extra_body_effort"]) == (True, shown)
        request = provider_options.build_provider_options("deepseek", "deepseek-v4-pro", resolve_max_tokens=False)
        assert request["extra_body"]["reasoning_effort"] == value


def test_a_configuration_requests_cannot_be_built_from_offers_no_choice(write_config):
    write_config({"model_settings": {"moonshot/kimi-k3": {"default_parameters": {
        "extra_body": {"reasoning_effort": {"level": "max"}},
    }}}})
    assert describe("moonshot", "kimi-k3") is None


def test_describing_looks_the_model_up_once(write_config, monkeypatch):
    # Each lookup rebuilds the provider's model definitions: probing every level must not repeat it.
    write_config({})
    calls = []
    find = provider_options._find_raw_model_metadata

    def counting(provider_id, model_id):
        calls.append((provider_id, model_id))
        return find(provider_id, model_id)

    monkeypatch.setattr(provider_options, "_find_raw_model_metadata", counting)
    assert describe() == choice()
    assert calls == [("openai", "gpt-5.4")]
    calls.clear()
    request_effort()
    request_effort()
    assert len(calls) > 1  # outside describing, requests look the model up as before


def test_a_gateway_whose_extra_body_has_no_effort_offers_no_choice(write_config, monkeypatch):
    # The model's own extra_body replaces the generated one on a generic gateway: no level is sent.
    write_config({"model_settings": {"openai-compatible/gpt-5.4": {"default_parameters": {"extra_body": {"enable_thinking": True}}}}})
    monkeypatch.setattr(provider_options, "_get_reasoning_effort_map", lambda *_args: {"low": "low", "high": "high"})
    assert describe("openai-compatible", "gpt-5.4") is None


def test_a_single_level_is_no_choice(write_config, monkeypatch):
    write_config({})
    monkeypatch.setattr(provider_options, "_get_reasoning_effort_map", lambda *_args: {"high": "adaptive"})
    assert describe() is None


def test_a_model_without_effort_levels_offers_no_choice(write_config):
    write_config({"default_models": {"default_parameters": {"reasoning_effort": "low"}}})
    assert describe("openai-compatible", "no-such-model") is None


# The level picked in the chat composer for one turn (the user message's variant).


def turn_request(provider_id: str = "openai", model_id: str = "gpt-5.4", turn=None) -> dict:
    return provider_options.build_provider_options(
        provider_id, model_id, turn_reasoning_effort=turn, resolve_max_tokens=False,
    )


@pytest.mark.parametrize(("value", "level"), [
    ("low", "low"), (" XHigh ", "xhigh"), ("max", "max"), ("minimal", "minimal"),
    ("turbo", None), ("concise", None), ("", None), (None, None), (3, None),
])
def test_only_the_reasoning_levels_name_a_turns_choice(value, level):
    assert provider_options.normalize_reasoning_effort(value) == level


def test_a_turns_choice_replaces_the_configured_level_for_that_turn(write_config):
    write_config({
        "default_models": {"default_parameters": {"reasoning_effort": "medium"}},
        "model_settings": {"openai/gpt-5.4": {"default_parameters": {"reasoning_effort": "low"}}},
    })
    assert turn_request(turn="xhigh") == {"reasoningEffort": "xhigh"}
    # Nothing is saved: a turn without a choice still uses the model's setting.
    assert request_effort() == "low"
    assert describe()["effective"] == "low"


def test_a_turns_choice_the_model_lacks_lands_where_a_setting_would(write_config):
    write_config({})
    assert turn_request(turn="max") == {"reasoningEffort": "xhigh"}
    assert turn_request(turn="minimal") == {"reasoningEffort": "low"}


def test_a_name_that_is_no_level_keeps_the_configured_level(write_config):
    write_config({"model_settings": {"openai/gpt-5.4": {"default_parameters": {"reasoning_effort": "medium"}}}})
    for turn in ("turbo", "", None):
        assert turn_request(turn=turn) == {"reasoningEffort": "medium"}


def test_a_turns_choice_reaches_models_that_take_the_level_in_extra_body(write_config):
    write_config({})
    assert turn_request("deepseek", "deepseek-v4-pro", turn="max")["extra_body"] == {
        "thinking": {"type": "enabled"}, "reasoning_effort": "max",
    }
    assert turn_request("moonshot", "kimi-k3", turn="low")["extra_body"] == {"reasoning_effort": "low"}


def test_an_extra_body_effort_still_wins_over_a_turns_choice(write_config):
    write_config({"model_settings": {"moonshot/kimi-k3": {"default_parameters": {
        "extra_body": {"reasoning_effort": "max"},
    }}}})
    assert turn_request("moonshot", "kimi-k3", turn="low")["extra_body"]["reasoning_effort"] == "max"


def test_with_reasoning_off_a_turns_choice_changes_only_what_the_switch_leaves(write_config):
    write_config({"model_settings": {
        "openai/gpt-5.4": {"default_parameters": {"enable_thinking": False}},
        "moonshot/kimi-k3": {"default_parameters": {"enable_thinking": False}},
    }})
    assert describe()["reasoning_off"] is True
    assert turn_request(turn="xhigh") == {}
    # Kimi K3 sends the level with the switch off as well.
    assert describe("moonshot", "kimi-k3")["reasoning_off"] is True
    assert turn_request("moonshot", "kimi-k3", turn="max") == {"extra_body": {"reasoning_effort": "max"}}


def test_reasoning_off_follows_the_switch_requests_use(write_config):
    write_config({"default_models": {"default_parameters": {"enable_thinking": False}}})
    assert describe()["reasoning_off"] is True
    write_config({
        "default_models": {"default_parameters": {"enable_thinking": False}},
        "model_settings": {"openai/gpt-5.4": {"default_parameters": {"enable_thinking": True}}},
    })
    assert describe()["reasoning_off"] is False
    assert turn_request(turn="low") == {"reasoningEffort": "low"}


def _client() -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def admin(request, call_next):
        request.state.auth_user = AuthUser(id="admin-1", username="admin", role="admin", status="active", must_reset_password=False)
        return await call_next(request)

    app.include_router(model_routes.router, prefix="/api/model")
    return TestClient(app, raise_server_exceptions=True)


def test_the_settings_read_carries_the_choice(write_config):
    write_config({"model_settings": {"openai/gpt-5.4": {"enabled": True, "default_parameters": {"enable_thinking": True, "reasoning_effort": "low"}}}})
    client = _client()

    with_levels = client.get("/api/model/v2/settings/openai/gpt-5.4", params={"reasoning": "true"})
    assert with_levels.status_code == 200, with_levels.text
    body = with_levels.json()
    assert body["default_parameters"] == {"enable_thinking": True, "reasoning_effort": "low"}
    assert body["reasoning_effort_options"] == choice(configured="low", effective="low")

    without = client.get("/api/model/v2/settings/openai-compatible/no-such-model", params={"reasoning": "true"})
    assert without.status_code == 200, without.text
    assert without.json()["reasoning_effort_options"] is None
    assert without.json()["enabled"] is True


def test_the_settings_read_for_the_model_list_does_not_describe_the_choice(write_config, monkeypatch):
    # The list reads every model's settings: describing each would rebuild definitions per model.
    def refuse(*_args):
        raise AssertionError("described without being asked")

    monkeypatch.setattr(provider_options, "describe_reasoning_effort", refuse)
    write_config({"model_settings": {"openai/gpt-5.4": {"enabled": False}}})
    plain = _client().get("/api/model/v2/settings/openai/gpt-5.4")
    assert plain.status_code == 200, plain.text
    assert plain.json()["enabled"] is False
    assert "reasoning_effort_options" not in plain.json()
